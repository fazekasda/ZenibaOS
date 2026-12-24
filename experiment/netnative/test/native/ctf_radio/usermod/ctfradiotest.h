// SPDX-License-Identifier: Apache-2.0
// What chip.h offers to ctfradiotest.c.
#ifndef ZENIBA_CTF_RADIO_TEST_H
#define ZENIBA_CTF_RADIO_TEST_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define CTR_EXIT_REBOOT 77
#define CTR_EXIT_DEFECT 78
#define CTR_EXIT_GUARD 79
#define CTR_PHONES 12u
#define CTR_CONNS 20u

typedef struct {
    bool power, loaded, ap_up;
    int itf_state;
    uint32_t ap_ups, power_ups, calls, channel, maxassoc, rx_lost;
    const char *fault, *defect;
} ctr_chip_t;

typedef struct {
    bool assoc;
    uint8_t dhcp;
    uint32_t ip, requests, answers, heard;
} ctr_phone_t;

typedef struct {
    bool connected, fin, rst;
    uint32_t unacked;
    const uint8_t *in;
    uint32_t in_len;
} ctr_conn_t;

void ctr_instance(uint8_t slot, uint32_t generation, int32_t phase, const char *root);
void ctr_enter(uint8_t slot, uint32_t generation);
void ctr_core(int n);
int ctr_core_now(void);

void ctr_chip_fault(uint32_t in_calls, const char *name, uint8_t kind);
void ctr_chip_stuck(void);
void ctr_chip_lie(const char *what, uint32_t value);
void ctr_chip_quirk(uint32_t quirks);
char *ctr_chip_log(void);
const void *ctr_driver(size_t *len);
const char *ctr_printed(void);
void ctr_no_spin_lock(void);
void ctr_defect(const char *what);
ctr_chip_t ctr_chip(void);
const uint8_t *ctr_chip_key(size_t *len);

bool ctr_phone_join(uint32_t i);
void ctr_phone_part(uint32_t i);
void ctr_phone_lease(uint32_t i);
ctr_phone_t ctr_phone(uint32_t i);

void ctr_connect(uint32_t k, uint32_t phone, uint16_t port, uint16_t window);
void ctr_send(uint32_t k, const uint8_t *p, size_t len, uint32_t gap, uint8_t flags);
// A datagram of phone i, from a source address (host order, 0 for its own) to
// one (0 for the access point's).
void ctr_udp(uint32_t i, uint16_t sport, uint16_t dport, uint32_t from, uint32_t to, const uint8_t *p, size_t len);
// The oldest datagram of the badge to phone i: false if none. to is its address.
bool ctr_udp_got(uint32_t i, uint16_t *from, uint16_t *to, const uint8_t **p, size_t *len);
void ctr_fragments(uint32_t i, uint32_t n);
void ctr_pings(uint32_t i, uint32_t n);
void ctr_watchdog(int before);
void ctr_watchdog_now(uint32_t w[4]);
// An event of the access point, as the chip reports what a phone did.
void ctr_event(uint32_t type, uint32_t status, uint32_t reason);
void ctr_conn_set(uint32_t k, bool deaf, bool used);
ctr_conn_t ctr_conn(uint32_t k);

#endif
