// SPDX-License-Identifier: Apache-2.0
//
// Service registry and request records. See zeniba_ipc.h and docs/ipc.md.

#include "zeniba_ipc.h"

#include <string.h>

enum {
    R_FREE = 0,
    R_RESERVED, // the client is opening its handle
    R_QUEUED,   // waiting for the server to take it
    R_SERVING,  // the server has it and owes a reply
    R_DONE,     // ended: `status`, and for ZI_OK the reply, wait for the client
};

typedef struct {
    uint8_t state;
    int8_t status;
    uint8_t client_slot;
    uint8_t server_slot;
    uint32_t seq; // 26 bits, changes whenever the record is freed
    uint32_t client_generation;
    uint32_t server_generation;
    uint32_t service_seq;
    uint32_t client_handle; // 0 until committed
    uint32_t deadline_us;
    uint32_t order; // commit order, for FIFO service
    uint32_t len;
    uint8_t data[ZI_MSG_MAX];
} record_t;

// One registration per slot, so a registration's index is its slot.
typedef struct {
    uint32_t generation; // 0 when free
    uint32_t seq;        // 28 bits, changes with every registration
    uint32_t handle;
    uint32_t len;
    char name[ZI_NAME_MAX];
} service_t;

// Read by the lifecycle audit, which checks its size in the linked image.
record_t zi_records[ZI_RECORDS];
static service_t services[ZI_SLOTS];
static uint32_t order_next;
static zi_stats_t stats;

#define RECORD_SEQ_MASK 0x3ffffffu
#define SERVICE_SEQ_MASK 0xfffffffu

static uint32_t next_seq(uint32_t seq, uint32_t mask) {
    seq = (seq + 1) & mask;
    return seq == 0 ? 1 : seq;
}

// Request IDs and tokens stay below 2^29, a small int on the badge.
static uint32_t make_rid(uint32_t index, uint32_t seq) {
    return (seq << 3) | index;
}

static uint32_t make_token(uint32_t slot, uint32_t seq) {
    return (seq << 1) | slot;
}

static void free_record(record_t *r) {
    uint32_t seq = next_seq(r->seq, RECORD_SEQ_MASK);
    memset(r, 0, sizeof(*r) - sizeof(r->data));
    r->seq = seq;
}

static uint32_t records_in_use(void) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
        n += zi_records[i].state != R_FREE;
    }
    return n;
}

static void note_in_use(void) {
    uint32_t n = records_in_use();
    if (n > stats.records_max) {
        stats.records_max = n;
    }
}

// Handles collected under the lock and signalled after it, with the record
// they belong to. A client handle that is no longer live frees its record.
typedef struct {
    uint32_t n;
    uint32_t handle[ZI_RECORDS + ZI_SLOTS];
    int32_t record[ZI_RECORDS + ZI_SLOTS]; // -1 for a service handle
    uint32_t seq[ZI_RECORDS + ZI_SLOTS];
} signals_t;

static void push_signal(signals_t *s, uint32_t handle, int32_t record, uint32_t seq) {
    if (handle != 0 && s->n < ZI_RECORDS + ZI_SLOTS) {
        s->handle[s->n] = handle;
        s->record[s->n] = record;
        s->seq[s->n] = seq;
        s->n++;
    }
}

static void send_signals(const signals_t *s) {
    for (uint32_t i = 0; i < s->n; ++i) {
        if (zi_port_signal(s->handle[i]) || s->record[i] < 0) {
            // A service handle that is gone is found by zi_poll().
            continue;
        }
        uint32_t st = zi_port_lock();
        record_t *r = &zi_records[s->record[i]];
        if (r->seq == s->seq[i] && r->client_handle == s->handle[i]) {
            free_record(r);
            stats.abandoned++;
        }
        zi_port_unlock(st);
    }
}

// Ends a queued or serving record with `status` and arranges the client's
// signal. With the lock held.
static void end_record(signals_t *s, uint32_t index, int status) {
    record_t *r = &zi_records[index];
    r->state = R_DONE;
    r->status = (int8_t)status;
    r->len = 0;
    push_signal(s, r->client_handle, (int32_t)index, r->seq);
}

// Whether a queued or serving request's deadline has passed at `now_us`.
// Deadlines are microseconds on the 32-bit monotonic timer, compared as a
// signed difference, so they survive the timer's wrap as long as a deadline
// lies less than 2^31 us (about 35 minutes) ahead. ZI_TIMEOUT_MAX_MS keeps
// every deadline within 60 s. The deadline instant itself counts as
// expired. With the lock held.
static bool expired(const record_t *r, uint32_t now_us) {
    return (r->state == R_QUEUED || r->state == R_SERVING) && (int32_t)(now_us - r->deadline_us) >= 0;
}

// Ends an expired request with ZI_TIMEOUT. A record can expire only once,
// because ending it moves it to R_DONE. With the lock held.
static void time_out(signals_t *s, uint32_t index) {
    end_record(s, index, ZI_TIMEOUT);
    stats.timeouts++;
}

// Removes the registration of `slot` and ends what it owed. With the lock
// held.
static void drop_service(signals_t *s, uint32_t slot) {
    service_t *svc = &services[slot];
    if (svc->generation == 0) {
        return;
    }
    for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
        record_t *r = &zi_records[i];
        if (r->service_seq != svc->seq || r->server_slot != slot) {
            continue;
        }
        if (r->state == R_QUEUED || r->state == R_SERVING) {
            end_record(s, i, ZI_PEER_GONE);
            stats.peer_gone++;
        } else if (r->state == R_RESERVED) {
            // zi_commit() finds the registration gone and frees it.
            r->service_seq = 0;
        }
    }
    uint32_t seq = svc->seq;
    memset(svc, 0, sizeof(*svc));
    svc->seq = seq;
    stats.unregistered++;
}

static service_t *find_token(uint32_t token) {
    uint32_t slot = token & 1u;
    service_t *svc = &services[slot];
    if (svc->generation == 0 || make_token(slot, svc->seq) != token) {
        return NULL;
    }
    return svc;
}

void zi_reset(void) {
    uint32_t st = zi_port_lock();
    for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
        // Keep the sequence moving, so request IDs of a previous run stay
        // stale.
        free_record(&zi_records[i]);
    }
    for (uint32_t i = 0; i < ZI_SLOTS; ++i) {
        uint32_t seq = services[i].seq;
        memset(&services[i], 0, sizeof(services[i]));
        services[i].seq = seq;
    }
    order_next = 0;
    memset(&stats, 0, sizeof(stats));
    zi_port_unlock(st);
}

bool zi_name_valid(const char *name, uint32_t len) {
    if (len == 0 || len > ZI_NAME_MAX || !(name[0] >= 'a' && name[0] <= 'z')) {
        return false;
    }
    for (uint32_t i = 0; i < len; ++i) {
        char c = name[i];
        bool ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-' || c == '.';
        if (!ok) {
            return false;
        }
    }
    return true;
}

static service_t *find_name(const char *name, uint32_t len) {
    for (uint32_t i = 0; i < ZI_SLOTS; ++i) {
        service_t *svc = &services[i];
        if (svc->generation != 0 && svc->len == len && memcmp(svc->name, name, len) == 0) {
            return svc;
        }
    }
    return NULL;
}

int zi_register(uint8_t slot, uint32_t generation, const char *name, uint32_t len, uint32_t handle,
    uint32_t *token) {
    if (slot >= ZI_SLOTS || generation == 0 || handle == 0 || !zi_name_valid(name, len)) {
        return ZI_ARGUMENT;
    }
    signals_t s = {0};
    uint32_t st = zi_port_lock();
    service_t *svc = &services[slot];
    int rc;
    if (svc->generation == generation) {
        rc = ZI_ARGUMENT;
    } else {
        // An earlier instance of this slot that was never torn down loses
        // its registration first.
        drop_service(&s, slot);
        service_t *other = find_name(name, len);
        if (other != NULL) {
            rc = ZI_BUSY;
            stats.busy++;
        } else {
            svc->generation = generation;
            svc->seq = next_seq(svc->seq, SERVICE_SEQ_MASK);
            svc->handle = handle;
            svc->len = len;
            memcpy(svc->name, name, len);
            *token = make_token(slot, svc->seq);
            stats.registered++;
            rc = ZI_OK;
        }
    }
    zi_port_unlock(st);
    send_signals(&s);
    return rc;
}

int zi_unregister(uint8_t slot, uint32_t generation, uint32_t *handle) {
    if (slot >= ZI_SLOTS) {
        return ZI_ARGUMENT;
    }
    signals_t s = {0};
    uint32_t st = zi_port_lock();
    int rc = ZI_STALE;
    if (services[slot].generation == generation && generation != 0) {
        *handle = services[slot].handle;
        drop_service(&s, slot);
        rc = ZI_OK;
    }
    zi_port_unlock(st);
    send_signals(&s);
    return rc;
}

static int lookup(const char *name, uint32_t len, uint32_t *token, bool count) {
    uint32_t st = zi_port_lock();
    service_t *svc = find_name(name, len);
    int rc = ZI_MISSING;
    if (svc != NULL) {
        *token = make_token((uint32_t)(svc - services), svc->seq);
        rc = ZI_OK;
    } else if (count) {
        stats.missing++;
    }
    zi_port_unlock(st);
    return rc;
}

int zi_lookup(const char *name, uint32_t len, uint32_t *token) {
    return lookup(name, len, token, false);
}

int zi_target(const char *name, uint32_t len, uint32_t *token) {
    return lookup(name, len, token, true);
}

int zi_reserve(uint8_t slot, uint32_t generation, uint32_t token, uint32_t *record) {
    if (slot >= ZI_SLOTS || generation == 0) {
        return ZI_ARGUMENT;
    }
    uint32_t st = zi_port_lock();
    service_t *svc = find_token(token);
    int rc = ZI_OK;
    if (svc == NULL) {
        rc = ZI_MISSING;
        stats.missing++;
    } else {
        uint32_t mine = 0, queued = 0;
        int32_t free_index = -1;
        for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
            record_t *r = &zi_records[i];
            if (r->state == R_FREE) {
                if (free_index < 0) {
                    free_index = (int32_t)i;
                }
                continue;
            }
            if (r->client_slot == slot && r->client_generation == generation) {
                mine++;
            }
            if (r->service_seq == svc->seq && r->server_slot == (token & 1u)
                && (r->state == R_RESERVED || r->state == R_QUEUED)) {
                queued++;
            }
        }
        if (mine >= ZI_PER_CLIENT) {
            rc = ZI_LIMIT;
            stats.limit++;
        } else if (queued >= ZI_QUEUE_DEPTH || free_index < 0) {
            rc = ZI_BUSY;
            stats.busy++;
        } else {
            record_t *r = &zi_records[free_index];
            r->state = R_RESERVED;
            r->client_slot = slot;
            r->client_generation = generation;
            r->server_slot = (uint8_t)(token & 1u);
            r->server_generation = svc->generation;
            r->service_seq = svc->seq;
            *record = (uint32_t)free_index;
            note_in_use();
        }
    }
    zi_port_unlock(st);
    return rc;
}

void zi_release(uint32_t record) {
    if (record >= ZI_RECORDS) {
        return;
    }
    uint32_t st = zi_port_lock();
    if (zi_records[record].state == R_RESERVED) {
        free_record(&zi_records[record]);
    }
    zi_port_unlock(st);
}

int zi_commit(uint32_t record, uint32_t handle, const uint8_t *data, uint32_t len, uint32_t deadline_us) {
    if (record >= ZI_RECORDS || len > ZI_MSG_MAX || handle == 0) {
        return ZI_ARGUMENT;
    }
    signals_t s = {0};
    uint32_t st = zi_port_lock();
    record_t *r = &zi_records[record];
    int rc = ZI_OK;
    if (r->state != R_RESERVED) {
        rc = ZI_ARGUMENT;
    } else {
        service_t *svc = &services[r->server_slot];
        if (r->service_seq == 0 || svc->generation == 0 || svc->seq != r->service_seq) {
            free_record(r);
            rc = ZI_MISSING;
            stats.missing++;
        } else {
            r->state = R_QUEUED;
            r->client_handle = handle;
            r->deadline_us = deadline_us;
            r->order = order_next++;
            r->len = len;
            memcpy(r->data, data, len);
            stats.requests++;
            if (len > stats.bytes_max) {
                stats.bytes_max = len;
            }
            uint32_t queued = 0;
            for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
                const record_t *q = &zi_records[i];
                queued += q->state == R_QUEUED && q->service_seq == r->service_seq
                    && q->server_slot == r->server_slot;
            }
            if (queued > stats.queue_max) {
                stats.queue_max = queued;
            }
            push_signal(&s, svc->handle, -1, 0);
        }
    }
    zi_port_unlock(st);
    send_signals(&s);
    return rc;
}

int zi_take_request(uint8_t slot, uint32_t generation, uint32_t *rid, uint8_t *data, uint32_t *len) {
    if (slot >= ZI_SLOTS) {
        return ZI_ARGUMENT;
    }
    signals_t s = {0};
    uint32_t st = zi_port_lock();
    // Read inside the critical section that decides.
    uint32_t now_us = zi_port_now_us();
    service_t *svc = &services[slot];
    int rc = ZI_STALE;
    if (svc->generation == generation && generation != 0) {
        int32_t oldest = -1;
        uint32_t waiting = 0;
        for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
            const record_t *r = &zi_records[i];
            if (r->state != R_QUEUED || r->service_seq != svc->seq || r->server_slot != slot) {
                continue;
            }
            if (expired(r, now_us)) {
                // Its client hears TIMEOUT now, whether or not core 0 has
                // polled, and the server never sees it.
                time_out(&s, i);
                continue;
            }
            waiting++;
            if (oldest < 0 || (int32_t)(r->order - zi_records[oldest].order) < 0) {
                oldest = (int32_t)i;
            }
        }
        if (oldest >= 0) {
            record_t *r = &zi_records[oldest];
            r->state = R_SERVING;
            *rid = make_rid((uint32_t)oldest, r->seq);
            *len = r->len;
            memcpy(data, r->data, r->len);
            stats.taken++;
            rc = ZI_OK;
            if (waiting > 1) {
                push_signal(&s, svc->handle, -1, 0);
            }
        }
    }
    zi_port_unlock(st);
    send_signals(&s);
    return rc;
}

int zi_reply(uint8_t slot, uint32_t generation, uint32_t rid, const uint8_t *data, uint32_t len) {
    uint32_t index = rid & 7u;
    if (index >= ZI_RECORDS || len > ZI_MSG_MAX) {
        return ZI_ARGUMENT;
    }
    signals_t s = {0};
    uint32_t st = zi_port_lock();
    uint32_t now_us = zi_port_now_us();
    record_t *r = &zi_records[index];
    int rc = ZI_STALE;
    bool mine = r->state == R_SERVING && make_rid(index, r->seq) == rid && r->server_slot == slot
        && r->server_generation == generation && generation != 0;
    if (mine && expired(r, now_us)) {
        // Too late: the client gets TIMEOUT, not this reply, even if core 0
        // has not polled since the deadline.
        time_out(&s, index);
        stats.stale_replies++;
        rc = ZI_TIMEOUT;
    } else if (mine) {
        r->state = R_DONE;
        r->status = ZI_OK;
        r->len = len;
        memcpy(r->data, data, len);
        stats.replies++;
        if (len > stats.bytes_max) {
            stats.bytes_max = len;
        }
        push_signal(&s, r->client_handle, (int32_t)index, r->seq);
        rc = ZI_OK;
    } else {
        stats.stale_replies++;
    }
    zi_port_unlock(st);
    send_signals(&s);
    return rc;
}

static int32_t find_client(uint8_t slot, uint32_t generation, uint32_t handle) {
    for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
        const record_t *r = &zi_records[i];
        if (r->state != R_FREE && r->client_handle == handle && handle != 0 && r->client_slot == slot
            && r->client_generation == generation) {
            return (int32_t)i;
        }
    }
    return -1;
}

int zi_take_result(uint8_t slot, uint32_t generation, uint32_t handle, int *status, uint8_t *data,
    uint32_t *len) {
    uint32_t st = zi_port_lock();
    int32_t i = find_client(slot, generation, handle);
    int rc = ZI_STALE;
    if (i >= 0) {
        record_t *r = &zi_records[i];
        if (r->state != R_DONE) {
            rc = ZI_PENDING;
        } else {
            *status = r->status;
            *len = r->status == ZI_OK ? r->len : 0;
            memcpy(data, r->data, *len);
            free_record(r);
            stats.results++;
            rc = ZI_OK;
        }
    }
    zi_port_unlock(st);
    return rc;
}

bool zi_cancel(uint8_t slot, uint32_t generation, uint32_t handle) {
    uint32_t st = zi_port_lock();
    int32_t i = find_client(slot, generation, handle);
    if (i >= 0) {
        free_record(&zi_records[i]);
        stats.abandoned++;
    }
    zi_port_unlock(st);
    return i >= 0;
}

void zi_poll(void) {
    signals_t s = {0};
    // Liveness is asked with the lock released, so take a snapshot first.
    uint32_t handles[ZI_RECORDS], seqs[ZI_RECORDS], gens[ZI_RECORDS];
    uint8_t slots[ZI_RECORDS];
    service_t svcs[ZI_SLOTS];
    uint32_t st = zi_port_lock();
    uint32_t now_us = zi_port_now_us();
    for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
        record_t *r = &zi_records[i];
        if (expired(r, now_us)) {
            time_out(&s, i);
        }
        handles[i] = r->state == R_FREE || r->state == R_RESERVED ? 0 : r->client_handle;
        seqs[i] = r->seq;
        gens[i] = r->client_generation;
        slots[i] = r->client_slot;
    }
    memcpy(svcs, services, sizeof(svcs));
    zi_port_unlock(st);
    send_signals(&s);

    for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
        if (handles[i] == 0 || zi_port_live(handles[i], slots[i], gens[i])) {
            continue;
        }
        // The client cancelled its handle or stopped.
        st = zi_port_lock();
        record_t *r = &zi_records[i];
        if (r->seq == seqs[i] && r->client_handle == handles[i] && r->state != R_FREE) {
            free_record(r);
            stats.abandoned++;
        }
        zi_port_unlock(st);
    }
    for (uint32_t slot = 0; slot < ZI_SLOTS; ++slot) {
        const service_t *svc = &svcs[slot];
        if (svc->generation == 0) {
            continue;
        }
        if (zi_port_live(svc->handle, (uint8_t)slot, svc->generation)
            && zi_port_instance((uint8_t)slot, svc->generation)) {
            continue;
        }
        signals_t gone = {0};
        st = zi_port_lock();
        if (services[slot].generation == svc->generation && services[slot].seq == svc->seq) {
            drop_service(&gone, slot);
        }
        zi_port_unlock(st);
        send_signals(&gone);
    }
}

uint32_t zi_stop_slot(uint8_t slot) {
    if (slot >= ZI_SLOTS) {
        return 0;
    }
    signals_t s = {0};
    uint32_t touched = 0;
    uint32_t st = zi_port_lock();
    for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
        record_t *r = &zi_records[i];
        if (r->state != R_FREE && r->client_slot == slot) {
            free_record(r);
            stats.abandoned++;
            touched++;
        }
    }
    uint32_t before = stats.peer_gone;
    drop_service(&s, slot);
    touched += stats.peer_gone - before;
    zi_port_unlock(st);
    send_signals(&s);
    return touched;
}

uint32_t zi_count(uint8_t slot) {
    uint32_t n = 0;
    uint32_t st = zi_port_lock();
    for (uint32_t i = 0; i < ZI_RECORDS; ++i) {
        const record_t *r = &zi_records[i];
        n += r->state != R_FREE && (slot == 0xffu || r->client_slot == slot);
    }
    zi_port_unlock(st);
    return n;
}

zi_stats_t zi_stats(void) {
    uint32_t st = zi_port_lock();
    zi_stats_t copy = stats;
    zi_port_unlock(st);
    return copy;
}

uint32_t zi_table_bytes(void) {
    return (uint32_t)(sizeof(zi_records) + sizeof(services));
}
