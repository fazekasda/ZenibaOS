// SPDX-License-Identifier: Apache-2.0
//
// Host test of the non-blocking DNS table (c/zeniba_dns.c) against a scripted
// lwIP. Covers cached answers, pending lookups, failures, a full table,
// cancellation with a late callback, reuse of an entry while lwIP still holds
// the old request, reset, and refused names. Run by the network-service-tests
// check.
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "zeniba_dns.h"
#include "zeniba_dns_lwip.h"

int stub_lock_depth;
int stub_lock_violations;

// What the next dns_gethostbyname() call returns, and the requests lwIP holds.
static err_t next_result = ERR_INPROGRESS;
static uint32_t next_cached = 0;
static struct {
    dns_found_callback cb;
    void *arg;
    char name[256];
} held[16];
static int n_held;
static int calls_unlocked;

err_t dns_gethostbyname(const char *hostname, ip_addr_t *addr, dns_found_callback found, void *arg) {
    if (stub_lock_depth != 1) {
        calls_unlocked++;
    }
    if (next_result == ERR_OK) {
        addr->addr = next_cached;
        return ERR_OK;
    }
    if (next_result == ERR_INPROGRESS) {
        assert(n_held < 16);
        held[n_held].cb = found;
        held[n_held].arg = arg;
        snprintf(held[n_held].name, sizeof(held[n_held].name), "%s", hostname);
        n_held++;
    }
    return next_result;
}

// lwIP answers request i (as it would from PendSV, with the lock held).
static void answer(int i, uint32_t ip) {
    ip_addr_t a = {ip};
    stub_lock_depth++;
    held[i].cb(held[i].name, ip ? &a : NULL, held[i].arg);
    stub_lock_depth--;
}

static int start(const char *host, uint32_t *token) {
    return zn_dns_start(host, strlen(host), token);
}

static void test_cached_and_pending(void) {
    char out[ZN_DNS_ADDR_MAX];
    uint32_t t1, t2;
    next_result = ERR_OK;
    next_cached = 0x0a000001;
    assert(start("cached.test", &t1) == ZN_DNS_DONE);
    assert(zn_dns_poll(t1, out, sizeof out) == ZN_DNS_DONE);
    assert(strcmp(out, "10.0.0.1") == 0);
    // Polling again names no request.
    assert(zn_dns_poll(t1, out, sizeof out) == ZN_DNS_ESTALE);

    next_result = ERR_INPROGRESS;
    n_held = 0;
    assert(start("zeniba-fixture.test", &t2) == ZN_DNS_PENDING);
    assert(strcmp(held[0].name, "zeniba-fixture.test") == 0);
    assert(zn_dns_poll(t2, out, sizeof out) == ZN_DNS_PENDING);
    answer(0, 0xc0a80142);
    assert(zn_dns_poll(t2, out, sizeof out) == ZN_DNS_DONE);
    assert(strcmp(out, "192.168.1.66") == 0);
    assert(zn_dns_in_use() == 0);
}

static void test_failure(void) {
    char out[ZN_DNS_ADDR_MAX];
    uint32_t t;
    n_held = 0;
    next_result = ERR_INPROGRESS;
    assert(start("nx.test", &t) == ZN_DNS_PENDING);
    answer(0, 0);
    assert(zn_dns_poll(t, out, sizeof out) == ZN_DNS_EFAIL);
    assert(zn_dns_in_use() == 0);
    // An immediate lwIP refusal frees the entry and returns lwIP's error.
    next_result = ERR_VAL;
    assert(start("refused.test", &t) == ERR_VAL);
    assert(zn_dns_in_use() == 0);
}

static void test_full_cancel_late(void) {
    char out[ZN_DNS_ADDR_MAX];
    uint32_t t[ZN_DNS_SLOTS], extra;
    n_held = 0;
    next_result = ERR_INPROGRESS;
    for (int i = 0; i < ZN_DNS_SLOTS; i++) {
        assert(start("slow.test", &t[i]) == ZN_DNS_PENDING);
    }
    assert(zn_dns_in_use() == ZN_DNS_SLOTS);
    assert(start("one-more.test", &extra) == ZN_DNS_EBUSY);

    zn_dns_stats_t before, after;
    zn_dns_get_stats(&before);
    // Cancel entry 1 and reuse it for a new lookup while lwIP still holds
    // the cancelled request.
    zn_dns_cancel(t[1]);
    assert(zn_dns_in_use() == ZN_DNS_SLOTS - 1);
    uint32_t reused;
    assert(start("new.test", &reused) == ZN_DNS_PENDING);
    assert((reused & 0xff) == (t[1] & 0xff) && reused != t[1]);
    // The cancelled request answers late: the new lookup must not see it.
    answer(1, 0x01020304);
    assert(zn_dns_poll(reused, out, sizeof out) == ZN_DNS_PENDING);
    assert(zn_dns_poll(t[1], out, sizeof out) == ZN_DNS_ESTALE);
    answer(ZN_DNS_SLOTS, 0x05060708); // the reused entry's own request
    assert(zn_dns_poll(reused, out, sizeof out) == ZN_DNS_DONE);
    assert(strcmp(out, "5.6.7.8") == 0);
    zn_dns_get_stats(&after);
    assert(after.late == before.late + 1);
    assert(after.cancelled == before.cancelled + 1);

    // Reset frees everything, and the old callbacks are late.
    zn_dns_reset();
    assert(zn_dns_in_use() == 0);
    answer(0, 0x0a0a0a0a);
    answer(2, 0);
    zn_dns_get_stats(&after);
    assert(after.late == before.late + 3);
    for (int i = 0; i < ZN_DNS_SLOTS; i++) {
        assert(zn_dns_poll(t[i], out, sizeof out) == ZN_DNS_ESTALE);
    }
}

static void test_names_and_tokens(void) {
    char out[ZN_DNS_ADDR_MAX];
    uint32_t t = 0;
    char long_name[ZN_DNS_HOST_MAX + 2];
    memset(long_name, 'a', sizeof long_name - 1);
    long_name[sizeof long_name - 1] = 0;
    assert(zn_dns_start("", 0, &t) == ZN_DNS_EINVAL);
    assert(zn_dns_start(long_name, strlen(long_name), &t) == ZN_DNS_EINVAL);
    assert(zn_dns_start("a\0b", 3, &t) == ZN_DNS_EINVAL);
    assert(zn_dns_in_use() == 0);
    // Garbage tokens name nothing.
    assert(zn_dns_poll(0xffffffffu, out, sizeof out) == ZN_DNS_ESTALE);
    assert(zn_dns_poll(ZN_DNS_SLOTS, out, sizeof out) == ZN_DNS_ESTALE);
    zn_dns_cancel(0xffffffffu);
    // 65,536 reuses of one entry never produce token 0 or a token above 24 bits.
    next_result = ERR_OK;
    next_cached = 0x7f000001;
    for (int i = 0; i < 70000; i++) {
        assert(start("x.test", &t) == ZN_DNS_DONE);
        assert(t != 0 && (t >> 24) == 0 && (t >> 8) != 0);
        assert(zn_dns_poll(t, out, sizeof out) == ZN_DNS_DONE);
    }
}

int main(void) {
    test_cached_and_pending();
    test_failure();
    test_full_cancel_late();
    test_names_and_tokens();
    assert(stub_lock_depth == 0);
    assert(stub_lock_violations == 0);
    assert(calls_unlocked == 0);
    printf("host_dns: ok\n");
    return 0;
}
