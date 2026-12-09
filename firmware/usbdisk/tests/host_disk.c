// SPDX-License-Identifier: Apache-2.0
//
// Exclusive USB disk mode (task S05) through the pinned TinyUSB MSC class
// driver. This file includes the class driver source (msc_device.c from the
// tree the build passes: the S05 image's copy with the S02 and S05 patches,
// or a control without the S05 patch) with the USB device stack around it
// stubbed. The callbacks are the image's: firmware/usbdisk/msc_disk.c,
// compiled unchanged with ZD_HOST, over zeniba_disk.c, the S02 block rules
// and the S02 flash service against the simulated port in host_sim.c.
// Commands go in as Command Block Wrappers through mscd_xfer_cb(), exactly as
// the device stack delivers them.
//
//   host_disk                      the self-checks below
//   host_disk replay IMAGE SCRIPT  runs a host session (see replay()) against
//                                  a flash image and writes it back; the S05
//                                  session fixtures drive it

#include "class/msc/msc_device.c"

#include <stdio.h>
#include <stdlib.h>

#include "host_sim.h"
#include "zeniba_blockdev.h"
#include "zeniba_disk.h"
#include "zeniba_flash.h"

// msc_disk.c's S02 per-command busy budget.
extern zf_msc_retry_t zeniba_msc_retry;

static int failures, checks;
#define CHECK(c) do { checks++; if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)
#define CHECK_EQ(a, b) do { long long a_ = (long long)(a), b_ = (long long)(b); checks++; \
        if (a_ != b_) { printf("FAIL %s:%d: %s == %s (%lld != %lld)\n", __FILE__, __LINE__, #a, #b, a_, b_); failures++; } \
} while (0)

#define EP_OUT 0x01
#define EP_IN 0x81
#define BLOCK 4096u
#define BLOCKS (ZF_PUBLIC_BYTES / BLOCK)
#define MAX_XFER (32u * BLOCK)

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
static uint32_t in_bytes;            // IN data the device sent for the current command
static uint8_t *in_dest;             // where the host stores it
static uint8_t const *out_src;       // OUT data the host sends
static uint32_t out_sent;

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

// ---- zeniba_disk.c's port, simulated ----

static struct {
    bool disk_boot, fat_mounted, guests_idle, radio_off;
    uint32_t usb_starts, reboots, reboot_delay_ms, disk_requests;
    int reboot_stage;   // driver stage when the reboot was requested
} port;

bool zd_port_disk_boot(void) {
    return port.disk_boot;
}
bool zd_port_fat_mounted(void) {
    return port.fat_mounted;
}
bool zd_port_guests_idle(void) {
    return port.guests_idle;
}
bool zd_port_radio_off(void) {
    return port.radio_off;
}
void zd_port_usb_start(void) {
    port.usb_starts++;
}
void zd_port_reboot(uint32_t delay_ms) {
    port.reboots++;
    port.reboot_delay_ms = delay_ms;
    port.reboot_stage = _mscd_itf.stage;
}
void zd_port_reboot_to_disk(void) {
    port.disk_requests++;
}

// A new boot: FIRMWARE, nothing mounted, slots free, radio off.
static void new_boot(bool disk_boot) {
    memset(&port, 0, sizeof(port));
    port.disk_boot = disk_boot;
    port.guests_idle = true;
    port.radio_off = true;
    zd_reset_for_test();
}

// ---- the host side ----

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

typedef struct {
    uint8_t status;       // CSW status, 0xff if the command did not finish
    uint32_t residue;
    uint8_t key, asc, ascq;   // the sense a REQUEST SENSE would return
    uint32_t data;        // data bytes moved
} result_t;

// Sends a CBW with command `cmd` (len bytes), `total` data bytes in the
// given direction, and runs the host side until the CSW arrives. OUT data
// comes from `out`, IN data goes to `in` (either may be NULL).
static result_t scsi(const uint8_t *cmd, uint8_t cmd_len, uint32_t total, bool dir_in, const uint8_t *out,
    uint8_t *in) {
    result_t r = { 0xff, 0, 0, 0, 0, 0 };
    tud_msc_set_sense(0, 0, 0, 0);   // the previous failure's sense was read
    msc_cbw_t cbw;
    memset(&cbw, 0, sizeof(cbw));
    cbw.signature = MSC_CBW_SIGNATURE;
    cbw.tag = 0x5005;
    cbw.total_bytes = total;
    cbw.dir = dir_in ? TUSB_DIR_IN_MASK : 0;
    cbw.cmd_len = cmd_len;
    memcpy(cbw.command, cmd, cmd_len);
    memcpy(_mscd_epbuf.buf, &cbw, sizeof(cbw));
    _mscd_itf.csw.status = 0xff;
    in_bytes = 0;
    in_dest = in;
    out_src = out;
    out_sent = 0;
    mscd_xfer_cb(0, EP_OUT, XFER_RESULT_SUCCESS, sizeof(cbw));
    for (int guard = 0; guard < 100000; guard++) {
        if (event.pending) {
            event.pending = false;
            mscd_xfer_cb(0, event.ep, XFER_RESULT_SUCCESS, event.len);
        } else if (_mscd_itf.stage == MSC_STAGE_DATA && xfer_ep == EP_OUT && !stalled_out) {
            if (out_src != NULL) {
                memcpy(xfer_buf, out_src + out_sent, xfer_len);
            }
            out_sent += xfer_len;
            r.data += xfer_len;
            mscd_xfer_cb(0, EP_OUT, XFER_RESULT_SUCCESS, xfer_len);
        } else if (_mscd_itf.stage == MSC_STAGE_DATA && xfer_ep == EP_IN && !stalled_in) {
            if (in_dest != NULL) {
                memcpy(in_dest + in_bytes, xfer_buf, xfer_len);
            }
            in_bytes += xfer_len;
            r.data += xfer_len;
            mscd_xfer_cb(0, EP_IN, XFER_RESULT_SUCCESS, xfer_len);
        } else if (stalled_in) {
            clear_stall(EP_IN);   // the driver then sends the CSW
        } else if (_mscd_itf.stage == MSC_STAGE_STATUS_SENT) {
            r.status = _mscd_itf.csw.status;
            r.residue = _mscd_itf.csw.data_residue;
            r.key = _mscd_itf.sense_key;
            r.asc = _mscd_itf.add_sense_code;
            r.ascq = _mscd_itf.add_sense_qualifier;
            mscd_xfer_cb(0, EP_IN, XFER_RESULT_SUCCESS, sizeof(msc_csw_t));
            if (stalled_out) {
                clear_stall(EP_OUT);
            }
            return r;
        } else if (stalled_out) {
            // A failed OUT data stage: the host clears the halt and reads the CSW.
            clear_stall(EP_OUT);
            if (_mscd_itf.stage == MSC_STAGE_STATUS) {
                proc_stage_status(&_mscd_itf);
            }
        } else {
            return r;
        }
    }
    return r;
}

static result_t rw10(bool write, uint32_t lba, uint16_t blocks, uint32_t total, const uint8_t *out, uint8_t *in) {
    uint8_t cmd[10] = { write ? SCSI_CMD_WRITE_10 : SCSI_CMD_READ_10, 0,
        (uint8_t)(lba >> 24), (uint8_t)(lba >> 16), (uint8_t)(lba >> 8), (uint8_t)lba, 0,
        (uint8_t)(blocks >> 8), (uint8_t)blocks, 0 };
    return scsi(cmd, 10, total, !write, out, in);
}

static result_t write10(uint32_t lba, uint16_t blocks, const uint8_t *data) {
    return rw10(true, lba, blocks, (uint32_t)blocks * BLOCK, data, NULL);
}

static result_t read10(uint32_t lba, uint16_t blocks, uint8_t *data) {
    return rw10(false, lba, blocks, (uint32_t)blocks * BLOCK, NULL, data);
}

static result_t simple(uint8_t op, uint8_t b4, uint32_t total, uint8_t *in) {
    uint8_t cmd[10] = { op, 0, 0, 0, b4, 0, 0, 0, 0, 0 };
    uint8_t len = op >= 0x20 ? 10 : 6;
    return scsi(cmd, len, total, total > 0, NULL, in);
}

#define TUR() simple(SCSI_CMD_TEST_UNIT_READY, 0, 0, NULL)
#define SYNC() simple(0x35, 0, 0, NULL)
// START STOP UNIT, byte 4: bit 0 Start, bit 1 LoEj.
#define EJECT() simple(SCSI_CMD_START_STOP_UNIT, 0x02, 0, NULL)
#define LOAD() simple(SCSI_CMD_START_STOP_UNIT, 0x03, 0, NULL)

static result_t capacity(uint32_t *count, uint32_t *size) {
    uint8_t buf[8] = { 0 };
    result_t r = simple(SCSI_CMD_READ_CAPACITY_10, 0, 8, buf);
    *count = (((uint32_t)buf[0] << 24) | ((uint32_t)buf[1] << 16) | ((uint32_t)buf[2] << 8) | buf[3]) + 1u;
    *size = ((uint32_t)buf[4] << 24) | ((uint32_t)buf[5] << 16) | ((uint32_t)buf[6] << 8) | buf[7];
    return r;
}

static void expect(result_t r, uint8_t status, uint8_t key, uint8_t asc, uint8_t ascq, const char *what) {
    printf("   %-52s CSW %u, sense %02x/%02x/%02x, %u data bytes\n", what, r.status, r.key, r.asc, r.ascq, r.data);
    CHECK_EQ(r.status, status);
    CHECK_EQ(r.key, key);
    CHECK_EQ(r.asc, asc);
    CHECK_EQ(r.ascq, ascq);
}

static uint64_t fnv(const uint8_t *p, size_t n) {
    uint64_t h = 1469598103934665603ull;
    for (size_t i = 0; i < n; i++) {
        h = (h ^ p[i]) * 1099511628211ull;
    }
    return h;
}

typedef struct {
    uint64_t below, public_, private_, tail;
} digests_t;

static digests_t digests(void) {
    digests_t d = {
        fnv(sim_flash, ZF_PUBLIC_OFFSET),
        fnv(sim_flash + ZF_PUBLIC_OFFSET, ZF_PUBLIC_BYTES),
        fnv(sim_flash + ZF_PRIVATE_OFFSET, ZF_PRIVATE_BYTES),
        fnv(sim_flash + ZF_RESERVED_OFFSET, ZF_RESERVED_BYTES),
    };
    return d;
}

static uint32_t erases(void) {
    zf_stats_t s;
    zf_get_stats(&s);
    return s.erased_sectors;
}

static uint8_t buf[MAX_XFER], back[MAX_XFER];

static void fill(uint8_t *p, size_t n, uint32_t seed) {
    for (size_t i = 0; i < n; i++) {
        p[i] = (uint8_t)((i * 131u + seed * 7u + (i >> 12)) ^ seed);
    }
}

static void open_driver(void) {
    mscd_init();
    static uint8_t desc[sizeof(tusb_desc_interface_t) + 2 * sizeof(tusb_desc_endpoint_t)];
    memset(desc, 0, sizeof(desc));
    tusb_desc_interface_t *itf = (tusb_desc_interface_t *)desc;
    itf->bLength = sizeof(tusb_desc_interface_t);
    itf->bDescriptorType = TUSB_DESC_INTERFACE;
    itf->bNumEndpoints = 2;
    itf->bInterfaceClass = TUSB_CLASS_MSC;
    itf->bInterfaceSubClass = MSC_SUBCLASS_SCSI;
    itf->bInterfaceProtocol = MSC_PROTOCOL_BOT;
    CHECK(mscd_open(0, itf, sizeof(desc)) == sizeof(desc));
}

// ---- self-checks ----

static void refused_everything(const char *when) {
    uint32_t count = 0, size = 0;
    uint32_t e0 = erases();
    digests_t d0 = digests();
    expect(TUR(), MSC_CSW_STATUS_FAILED, 0x02, 0x3a, 0x00, "TEST UNIT READY");
    expect(capacity(&count, &size), MSC_CSW_STATUS_FAILED, 0x02, 0x3a, 0x00, "READ CAPACITY");
    memset(back, 0xa5, BLOCK);
    result_t r = read10(0, 1, back);
    expect(r, MSC_CSW_STATUS_FAILED, 0x02, 0x3a, 0x00, "READ10 block 0");
    CHECK_EQ(r.data, 0);
    fill(buf, BLOCK, 9);
    r = write10(0, 1, buf);
    expect(r, MSC_CSW_STATUS_FAILED, 0x02, 0x3a, 0x00, "WRITE10 block 0");
    CHECK_EQ(r.data, 0);
    r = write10(BLOCKS - 1, 1, buf);
    expect(r, MSC_CSW_STATUS_FAILED, 0x02, 0x3a, 0x00, "WRITE10 last block");
    expect(SYNC(), MSC_CSW_STATUS_FAILED, 0x02, 0x3a, 0x00, "SYNCHRONIZE CACHE");
    digests_t d1 = digests();
    CHECK_EQ(erases(), e0);
    CHECK(memcmp(&d0, &d1, sizeof(d0)) == 0);
    printf("   %s: nothing read, erased or programmed\n", when);
}

static int self_checks(void) {
    sim_reset();
    sim_bind_core(0);
    open_driver();
    const uint32_t last = BLOCKS - 1;
    uint32_t count, size;

    printf("-- normal boot with a cable: the disk is NOT READY, nothing stops\n");
    new_boot(false);
    refused_everything("normal boot");
    expect(EJECT(), MSC_CSW_STATUS_PASSED, 0, 0, 0, "an eject in a normal boot");
    CHECK_EQ(zd_state(), ZD_FIRMWARE);
    CHECK_EQ(port.reboots + port.disk_requests + port.usb_starts, 0);
    CHECK(port.guests_idle && port.radio_off);
    CHECK(zd_firmware_access(ZF_PUBLIC_OFFSET, BLOCK));
    CHECK_EQ(zd_export(), ZD_ENOTDISKBOOT);
    CHECK_EQ(zd_state(), ZD_FIRMWARE);
    refused_everything("export refused in a normal boot");

    printf("-- disk boot: export refused until nothing else owns the partition\n");
    new_boot(true);
    port.fat_mounted = true;
    CHECK_EQ(zd_export(), ZD_EMOUNTED);
    port.fat_mounted = false;
    port.guests_idle = false;
    CHECK_EQ(zd_export(), ZD_EGUESTS);
    port.guests_idle = true;
    port.radio_off = false;
    CHECK_EQ(zd_export(), ZD_ERADIO);
    port.radio_off = true;
    CHECK_EQ(zd_state(), ZD_FIRMWARE);
    CHECK_EQ(port.usb_starts, 0);
    zd_stats_t st;
    zd_get_stats(&st);
    CHECK_EQ(st.export_refused, 3);
    CHECK_EQ(st.last_refusal, 4);
    refused_everything("disk boot before the export");

    printf("-- export\n");
    CHECK_EQ(zd_export(), ZD_OK);
    CHECK_EQ(zd_state(), ZD_EXPORTED);
    CHECK_EQ(port.usb_starts, 1);
    CHECK_EQ(zd_export(), ZD_OK);   // a second call changes nothing
    CHECK_EQ(port.usb_starts, 1);
    expect(TUR(), MSC_CSW_STATUS_PASSED, 0, 0, 0, "TEST UNIT READY");
    expect(capacity(&count, &size), MSC_CSW_STATUS_PASSED, 0, 0, 0, "READ CAPACITY");
    CHECK_EQ(count, BLOCKS);
    CHECK_EQ(size, BLOCK);
    printf("   capacity %u blocks of %u bytes: the public partition only\n", count, size);

    printf("-- firmware access while the host owns the partition\n");
    CHECK(!zd_firmware_access(ZF_PUBLIC_OFFSET, BLOCK));
    CHECK(!zd_firmware_access(ZF_PUBLIC_OFFSET + ZF_PUBLIC_BYTES - BLOCK, BLOCK));
    CHECK(!zd_firmware_access(ZF_PUBLIC_OFFSET - BLOCK, 2 * BLOCK));      // recovery into public
    CHECK(!zd_firmware_access(ZF_PRIVATE_OFFSET - BLOCK, 2 * BLOCK));     // public into private
    CHECK(!zd_firmware_access(0, 0x1000000u));                            // all of flash
    CHECK(zd_firmware_access(ZF_PRIVATE_OFFSET, BLOCK));
    CHECK(zd_firmware_access(ZF_PUBLIC_OFFSET - BLOCK, BLOCK));
    CHECK(zd_firmware_access(0xfffff000u, BLOCK));
    CHECK(zd_firmware_access(ZF_PUBLIC_OFFSET, 0));
    zd_get_stats(&st);
    CHECK_EQ(st.firmware_refused, 5);

    printf("-- the last block\n");
    digests_t d0 = digests();
    fill(buf, BLOCK, 1);
    expect(write10(last, 1, buf), MSC_CSW_STATUS_PASSED, 0, 0, 0, "WRITE10 of the last block");
    // Acknowledged means on flash: the CSW is sent after the read-back.
    CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + last * BLOCK, buf, BLOCK) == 0);
    memset(back, 0, BLOCK);
    expect(read10(last, 1, back), MSC_CSW_STATUS_PASSED, 0, 0, 0, "READ10 of the last block");
    CHECK(memcmp(back, buf, BLOCK) == 0);
    digests_t d1 = digests();
    CHECK_EQ(d1.private_, d0.private_);
    CHECK_EQ(d1.tail, d0.tail);
    CHECK_EQ(d1.below, d0.below);

    printf("-- requests that straddle the last block or leave the disk\n");
    uint8_t before[BLOCK];
    memcpy(before, sim_flash + ZF_PUBLIC_OFFSET + last * BLOCK, BLOCK);
    uint32_t e0 = erases();
    fill(buf, 2 * BLOCK, 2);
    result_t r = write10(last, 2, buf);
    expect(r, MSC_CSW_STATUS_FAILED, 0x05, 0x21, 0x00, "WRITE10 of 2 blocks from the last");
    CHECK_EQ(r.data, 0);
    CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + last * BLOCK, before, BLOCK) == 0);
    r = write10(last - 7, 16, buf);
    expect(r, MSC_CSW_STATUS_FAILED, 0x05, 0x21, 0x00, "WRITE10 of 16 blocks from last - 7");
    r = read10(last, 2, back);
    expect(r, MSC_CSW_STATUS_FAILED, 0x05, 0x21, 0x00, "READ10 of 2 blocks from the last");
    CHECK_EQ(r.data, 0);
    expect(write10(last + 1, 1, buf), MSC_CSW_STATUS_FAILED, 0x05, 0x21, 0x00, "WRITE10 past the end");
    expect(read10(last + 1, 1, back), MSC_CSW_STATUS_FAILED, 0x05, 0x21, 0x00, "READ10 past the end");
    expect(write10(0xffffffffu, 2, buf), MSC_CSW_STATUS_FAILED, 0x05, 0x21, 0x00, "WRITE10 at LBA 2^32 - 1, wrapping");
    expect(read10(0xfffffffeu, 4, back), MSC_CSW_STATUS_FAILED, 0x05, 0x21, 0x00, "READ10 at LBA 2^32 - 2, wrapping");
    r = rw10(true, 10, 2, BLOCK, buf, NULL);
    expect(r, MSC_CSW_STATUS_FAILED, 0x05, 0x24, 0x00, "WRITE10 of 2 blocks with 4 KiB of data");
    r = rw10(true, 10, 8, 8 * 512, buf, NULL);
    expect(r, MSC_CSW_STATUS_FAILED, 0x05, 0x24, 0x00, "WRITE10 in 512-byte blocks");
    r = rw10(false, 10, 1, 69632, NULL, back);   // a 16-bit block size of 4096 after truncation
    expect(r, MSC_CSW_STATUS_FAILED, 0x05, 0x24, 0x00, "READ10 of 1 block with 68 KiB of data");
    CHECK_EQ(erases(), e0);
    d1 = digests();
    CHECK_EQ(d1.public_, fnv(sim_flash + ZF_PUBLIC_OFFSET, ZF_PUBLIC_BYTES));
    CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + last * BLOCK, before, BLOCK) == 0);
    printf("   no data moved, nothing erased\n");

    printf("-- a multi-block write, then SYNCHRONIZE CACHE\n");
    d0 = digests();
    fill(buf, 8 * BLOCK, 3);
    expect(write10(100, 8, buf), MSC_CSW_STATUS_PASSED, 0, 0, 0, "WRITE10 of 8 blocks at 100");
    CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + 100 * BLOCK, buf, 8 * BLOCK) == 0);
    expect(SYNC(), MSC_CSW_STATUS_PASSED, 0, 0, 0, "SYNCHRONIZE CACHE (10)");
    d1 = digests();
    CHECK_EQ(d1.private_, d0.private_);
    CHECK_EQ(d1.tail, d0.tail);
    CHECK_EQ(d1.below, d0.below);
    expect(read10(100, 8, back), MSC_CSW_STATUS_PASSED, 0, 0, 0, "READ10 of the same 8 blocks");
    CHECK(memcmp(back, buf, 8 * BLOCK) == 0);
    expect(simple(0x12, 0, 36, back), MSC_CSW_STATUS_PASSED, 0, 0, 0, "INQUIRY");
    expect(simple(0xa0, 0, 0, NULL), MSC_CSW_STATUS_FAILED, 0x05, 0x20, 0x00, "an unsupported command");

    printf("-- the S02 busy retry still applies\n");
    sim_cfg.refuse_every = 1;
    {
        fill(buf, BLOCK, 4);
        uint32_t calls_before = zeniba_msc_retry.gave_up;
        r = write10(200, 1, buf);
        sim_cfg.refuse_every = 0;
        expect(r, MSC_CSW_STATUS_FAILED, 0x03, 0x0c, 0x00, "WRITE10 with the service busy for good");
        CHECK_EQ(zeniba_msc_retry.gave_up, calls_before + 1);
        expect(write10(200, 1, buf), MSC_CSW_STATUS_PASSED, 0, 0, 0, "the same WRITE10, service free");
    }

    printf("-- eject: the status goes out, then the badge restarts\n");
    zd_get_stats(&st);
    uint32_t writes_before = st.msc_writes;
    r = EJECT();
    expect(r, MSC_CSW_STATUS_PASSED, 0, 0, 0, "START STOP UNIT (eject)");
    CHECK_EQ(zd_state(), ZD_EJECTED);
    CHECK_EQ(port.reboots, 1);
    CHECK_EQ(port.reboot_delay_ms, ZD_EJECT_REBOOT_MS);
    CHECK(port.reboot_delay_ms >= 100);
    // The callback ran before the driver queued the CSW, so the delayed
    // reset leaves time for the status the host just read.
    CHECK(port.reboot_stage == MSC_STAGE_DATA || port.reboot_stage == MSC_STAGE_STATUS);
    printf("   reboot requested in the callback (stage %d), %u ms later; CSW passed\n", port.reboot_stage,
        port.reboot_delay_ms);
    e0 = erases();
    d0 = digests();
    fill(buf, BLOCK, 5);
    expect(TUR(), MSC_CSW_STATUS_FAILED, 0x02, 0x3a, 0x00, "TEST UNIT READY after the eject");
    expect(write10(300, 1, buf), MSC_CSW_STATUS_FAILED, 0x02, 0x3a, 0x00, "WRITE10 after the eject");
    expect(read10(300, 1, back), MSC_CSW_STATUS_FAILED, 0x02, 0x3a, 0x00, "READ10 after the eject");
    expect(LOAD(), MSC_CSW_STATUS_PASSED, 0, 0, 0, "START STOP UNIT (load) after the eject");
    expect(EJECT(), MSC_CSW_STATUS_PASSED, 0, 0, 0, "a second eject");
    CHECK_EQ(port.reboots, 1);
    CHECK_EQ(zd_export(), ZD_EEJECTED);
    CHECK_EQ(zd_state(), ZD_EJECTED);
    CHECK_EQ(erases(), e0);
    d1 = digests();
    CHECK(memcmp(&d0, &d1, sizeof(d0)) == 0);
    CHECK(!zd_firmware_access(ZF_PUBLIC_OFFSET, BLOCK));
    zd_get_stats(&st);
    CHECK_EQ(st.msc_writes, writes_before);
    CHECK_EQ(st.ejects, 1);
    printf("   stats: exports %u, refusals %u, firmware refused %u, reads %u, writes %u, not ready %u, "
        "range %u, syncs %u, ejects %u\n", st.exports, st.export_refused, st.firmware_refused, st.msc_reads,
        st.msc_writes, st.msc_not_ready, st.msc_range, st.msc_syncs, st.ejects);

    printf("-- after the reset: firmware owns the partition again\n");
    new_boot(false);
    CHECK_EQ(zd_state(), ZD_FIRMWARE);
    CHECK(zd_firmware_access(ZF_PUBLIC_OFFSET, BLOCK));
    refused_everything("normal boot after the eject");

    printf("%d checks, %d failed\n", checks, failures);
    if (failures) {
        return 1;
    }
    printf("host_disk: ok\n");
    return 0;
}

// ---- replay: a host session against a flash image ----
//
// IMAGE holds flash from the public partition to the end of flash, as the
// unix-port fixtures' fake rp2.FLASH does. SCRIPT has one command per line:
//
//   boot disk|normal        a new boot of that kind (state FIRMWARE)
//   export                  zd_export(); prints its status
//   tur | sync | eject      the SCSI command
//   write LBA N FILE OFF    WRITE10 of N blocks from FILE at byte OFF, sent
//                           as the device's 4 KiB chunks
//   read LBA N FILE         READ10 of N blocks, appended to FILE
//   dump FILE               READ10 of the whole disk in 32-block commands
//   torn LBA                power lost inside the erase of LBA: the sector
//                           is left erased (what zf_write leaves between its
//                           erase and its program)
//   save                    writes IMAGE back
//
// Each SCSI command prints "csw <op> <status> <key>/<asc>/<ascq> <bytes>".

static size_t image_bytes(void) {
    return 0x1000000u - ZF_PUBLIC_OFFSET;
}

static int load_image(const char *path) {
    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        perror(path);
        return -1;
    }
    size_t n = fread(sim_flash + ZF_PUBLIC_OFFSET, 1, image_bytes(), f);
    fclose(f);
    if (n != image_bytes()) {
        fprintf(stderr, "%s: %zu bytes, expected %zu\n", path, n, image_bytes());
        return -1;
    }
    return 0;
}

static int save_image(const char *path) {
    FILE *f = fopen(path, "wb");
    if (f == NULL || fwrite(sim_flash + ZF_PUBLIC_OFFSET, 1, image_bytes(), f) != image_bytes()) {
        perror(path);
        return -1;
    }
    return fclose(f);
}

static void print_csw(const char *op, result_t r) {
    printf("csw %s %u %02x/%02x/%02x %u\n", op, r.status, r.key, r.asc, r.ascq, r.data);
}

static int replay(const char *image, const char *script) {
    sim_reset();
    sim_bind_core(0);
    open_driver();
    new_boot(false);
    if (load_image(image) != 0) {
        return 2;
    }
    FILE *s = fopen(script, "r");
    if (s == NULL) {
        perror(script);
        return 2;
    }
    static uint8_t *big;
    big = malloc(ZF_PUBLIC_BYTES);
    char line[1024];
    int status = 0;
    while (fgets(line, sizeof(line), s) != NULL) {
        char op[16] = "", file[900] = "";
        unsigned long a = 0, b = 0, c = 0;
        int n = sscanf(line, "%15s %lu %lu %899s %lu", op, &a, &b, file, &c);
        if (n <= 0 || op[0] == '#') {
            continue;
        }
        if (strcmp(op, "boot") == 0) {
            char kind[16] = "";
            sscanf(line, "%*s %15s", kind);
            new_boot(strcmp(kind, "disk") == 0);
            open_driver();
            printf("boot %s\n", kind);
        } else if (strcmp(op, "export") == 0) {
            zd_status_t st = zd_export();
            printf("export %d %s\n", st, zd_status_text(st));
        } else if (strcmp(op, "tur") == 0) {
            print_csw("tur", TUR());
        } else if (strcmp(op, "sync") == 0) {
            print_csw("sync", SYNC());
        } else if (strcmp(op, "eject") == 0) {
            print_csw("eject", EJECT());
            printf("state %d reboots %u delay %u\n", zd_state(), port.reboots, port.reboot_delay_ms);
        } else if (strcmp(op, "write") == 0 && n == 5) {
            FILE *f = fopen(file, "rb");
            if (f == NULL || b == 0 || b * BLOCK > ZF_PUBLIC_BYTES || fseek(f, (long)c, SEEK_SET) != 0
                || fread(big, BLOCK, b, f) != b) {
                fprintf(stderr, "bad write line: %s", line);
                status = 2;
                break;
            }
            fclose(f);
            print_csw("write", write10((uint32_t)a, (uint16_t)b, big));
        } else if (strcmp(op, "read") == 0) {
            char path[900] = "";
            sscanf(line, "%*s %*u %*u %899s", path);
            memset(big, 0, b * BLOCK);
            result_t r = read10((uint32_t)a, (uint16_t)b, big);
            print_csw("read", r);
            FILE *f = fopen(path, "ab");
            fwrite(big, 1, r.data, f);
            fclose(f);
        } else if (strcmp(op, "dump") == 0) {
            char path[900] = "";
            sscanf(line, "%*s %899s", path);
            FILE *f = fopen(path, "wb");
            uint32_t ok = 0;
            for (uint32_t lba = 0; lba < BLOCKS; lba += 32) {
                result_t r = read10(lba, 32, big);
                if (r.status != MSC_CSW_STATUS_PASSED) {
                    print_csw("dump", r);
                    break;
                }
                fwrite(big, 1, r.data, f);
                ok += r.data;
            }
            fclose(f);
            printf("dump %u bytes\n", ok);
        } else if (strcmp(op, "torn") == 0) {
            if (a < BLOCKS) {
                memset(sim_flash + ZF_PUBLIC_OFFSET + a * BLOCK, 0xff, BLOCK);
                printf("torn %lu\n", a);
            }
        } else if (strcmp(op, "save") == 0) {
            if (save_image(image) != 0) {
                status = 2;
                break;
            }
            printf("saved\n");
        } else {
            fprintf(stderr, "unknown line: %s", line);
            status = 2;
            break;
        }
    }
    fclose(s);
    free(big);
    zd_stats_t st;
    zd_get_stats(&st);
    printf("stats exports %u refused %u reads %u writes %u not_ready %u range %u syncs %u ejects %u\n",
        st.exports, st.export_refused, st.msc_reads, st.msc_writes, st.msc_not_ready, st.msc_range, st.msc_syncs,
        st.ejects);
    return status;
}

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc == 4 && strcmp(argv[1], "replay") == 0) {
        return replay(argv[2], argv[3]);
    }
    return self_checks();
}
