// SPDX-License-Identifier: Apache-2.0
//
// Deterministic fake clock and port for the native networking host tests
// (N05b). No host clock, socket or allocation: every value comes from the
// calls a test makes, so a run repeats exactly.
//
// Clock: a wrapping u32 millisecond counter that moves only when a test
// advances or sets it. Compare times with nf_elapsed(), which is wrap safe
// for intervals below 2^31 ms.
//
// Port: two fixed byte rings of NF_PORT_CAP bytes. The device writes into
// tx and reads from rx; the peer side (the test) sends into rx and receives
// from tx. A write into a full ring accepts only what fits. A test can make
// the next device operation fail with an error code.
//
// Defects: nf_defect() plants a known bug in the fake itself, so the
// suite can prove that its fixtures catch a fake that misbehaves. Defect 0
// is the correct fake; nf_reset() returns to it.
#ifndef NETFAKE_H
#define NETFAKE_H

#include <stddef.h>
#include <stdint.h>

#define NF_PORT_CAP 64u

enum nf_defect {
    NF_DEFECT_NONE = 0,
    NF_DEFECT_CLOCK_SATURATES = 1, // advance stops at 0xffffffff instead of wrapping
    NF_DEFECT_READ_LOSES_BYTE = 2, // device read drops the first byte
    NF_DEFECT_WRITE_OVERCOUNTS = 3, // a full write reports one byte more than it stored
    NF_DEFECT_RING_OVERRUN = 4, // a write into a full ring stores one byte past the buffer
    NF_DEFECT_SHIFT_OVERFLOW = 5, // advance computes an undefined shift
    NF_DEFECT_COUNT = 6,
};

void nf_reset(void);
// Returns 0, or -1 if the defect number is unknown.
int nf_defect(unsigned defect);

uint32_t nf_now(void);
void nf_set(uint32_t ms);
void nf_advance(uint32_t ms);
// now - since as a signed interval: negative while since is still ahead.
int32_t nf_elapsed(uint32_t since);

// Arms one failure: the next nf_write or nf_read returns -err and moves no
// byte. err must be positive; 0 disarms.
void nf_fail_next(int err);

// Device side. Return the byte count moved, or a negative error.
int nf_write(const uint8_t *data, size_t len);
int nf_read(uint8_t *buf, size_t len);

// Peer side. Never fail; return the byte count moved.
size_t nf_peer_send(const uint8_t *data, size_t len);
size_t nf_peer_recv(uint8_t *buf, size_t len);

// Bytes waiting in tx (device to peer) and rx (peer to device).
size_t nf_tx_pending(void);
size_t nf_rx_pending(void);

#endif
