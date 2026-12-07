// SPDX-License-Identifier: Apache-2.0
//
// Every register constant of the DMA admission rule (zeniba_flash_dma.h)
// against the pinned Pico SDK's RP2350 register headers, which the build
// passes on the include path. A mismatch fails the compile.
#include <stdio.h>

#include "hardware/regs/addressmap.h"
#include "hardware/regs/dma.h"
#include "hardware/regs/qmi.h"
#include "zeniba_flash_dma.h"

#define SAME(a, b) _Static_assert((a) == (b), #a " == " #b)

SAME(ZF_DMA_CTRL_EN, DMA_CH0_CTRL_TRIG_EN_BITS);
SAME(ZF_DMA_CTRL_DATA_SIZE_MASK, DMA_CH0_CTRL_TRIG_DATA_SIZE_BITS);
SAME(ZF_DMA_CTRL_DATA_SIZE_LSB, DMA_CH0_CTRL_TRIG_DATA_SIZE_LSB);
SAME(ZF_DMA_CTRL_INCR_READ, DMA_CH0_CTRL_TRIG_INCR_READ_BITS);
SAME(ZF_DMA_CTRL_INCR_READ_REV, DMA_CH0_CTRL_TRIG_INCR_READ_REV_BITS);
SAME(ZF_DMA_CTRL_INCR_WRITE, DMA_CH0_CTRL_TRIG_INCR_WRITE_BITS);
SAME(ZF_DMA_CTRL_INCR_WRITE_REV, DMA_CH0_CTRL_TRIG_INCR_WRITE_REV_BITS);
SAME(ZF_DMA_CTRL_RING_SIZE_MASK, DMA_CH0_CTRL_TRIG_RING_SIZE_BITS);
SAME(ZF_DMA_CTRL_RING_SIZE_LSB, DMA_CH0_CTRL_TRIG_RING_SIZE_LSB);
SAME(ZF_DMA_CTRL_RING_SEL, DMA_CH0_CTRL_TRIG_RING_SEL_BITS);
SAME(ZF_DMA_CTRL_CHAIN_MASK, DMA_CH0_CTRL_TRIG_CHAIN_TO_BITS);
SAME(ZF_DMA_CTRL_CHAIN_LSB, DMA_CH0_CTRL_TRIG_CHAIN_TO_LSB);
SAME(ZF_DMA_CTRL_BUSY, DMA_CH0_CTRL_TRIG_BUSY_BITS);
SAME(ZF_DMA_COUNT_MASK, DMA_CH0_TRANS_COUNT_COUNT_BITS);
SAME(ZF_DMA_MODE_LSB, DMA_CH0_TRANS_COUNT_MODE_LSB);
SAME(ZF_DMA_MODE_NORMAL, DMA_CH0_TRANS_COUNT_MODE_VALUE_NORMAL);
SAME(ZF_XIP_SPACE_START, XIP_BASE);
SAME(ZF_XIP_SPACE_END, SRAM_BASE);
SAME(ZF_IO_QSPI_BASE, IO_QSPI_BASE);
SAME(ZF_PADS_QSPI_BASE, PADS_QSPI_BASE);
SAME(ZF_XIP_CTRL_BASE, XIP_CTRL_BASE);
SAME(ZF_XIP_QMI_BASE, XIP_QMI_BASE);
SAME(ZF_DMA_BASE, DMA_BASE);
SAME(ZF_DMA_END, USBCTRL_BASE);
SAME(ZF_XIP_AUX_BASE, XIP_AUX_BASE);

int main(void) {
    // The 32 KiB windows cover each block's registers and nothing it does
    // not own: the next block starts at least that far on.
    int bad = 0;
    bad |= !(PADS_QSPI_BASE - IO_QSPI_BASE >= ZF_APB_BLOCK);
    bad |= !(XIP_QMI_BASE - XIP_CTRL_BASE >= ZF_APB_BLOCK);
    // The FIFO a read consumes lies in the protected QMI window.
    zf_span_t rx = { XIP_QMI_BASE + QMI_DIRECT_RX_OFFSET, XIP_QMI_BASE + QMI_DIRECT_RX_OFFSET + 3 };
    bad |= !zf_dma_protected(rx);
    // SRAM, the PIO FIFOs and the DMA block are not flash-protected.
    bad |= zf_dma_protected((zf_span_t){ SRAM_BASE, SRAM_END - 1 });
    bad |= zf_dma_protected((zf_span_t){ PIO0_BASE, PIO0_BASE + 0xfff });
    if (bad) {
        printf("FAIL host_dma_regs\n");
        return 1;
    }
    printf("host_dma_regs: ok (25 constants match the pinned SDK headers)\n");
    return 0;
}
