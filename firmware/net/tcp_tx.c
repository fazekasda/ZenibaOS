// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP TCP stream send (plan row N32). See tcp_tx.h for the contract,
// the handler ownership and the lock rules.
#include "tcp_tx.h"

#include <stddef.h>
#include <string.h>

#include "lwip/priv/tcp_priv.h" // tcp_do_output_nagle, as V1 modlwip uses it

void zn_tcp_tx_init(zn_tcp_tx_t *tx) {
    memset(tx, 0, sizeof(*tx));
}

// lwIP would accept at least one byte with a new segment.
static int room(const struct tcp_pcb *pcb) {
    return tcp_sndbuf(pcb) > 0 && tcp_sndqueuelen(pcb) < TCP_SND_QUEUELEN;
}

static uint32_t wake(zn_tcp_tx_t *tx, const struct tcp_pcb *pcb) {
    if (!tx->armed || pcb == NULL || !room(pcb))
        return 0;
    tx->armed = 0;
    tx->wakes++;
    return ZN_TCP_TX_WAKE_WRITABLE;
}

static zn_status_t lwip_status(err_t err) {
    switch (err) {
    case ERR_MEM:
    case ERR_BUF:
        return ZN_STATUS_NO_SPACE;
    case ERR_CONN:
    case ERR_CLSD:
    case ERR_RST:
    case ERR_ABRT:
        return ZN_STATUS_CLOSED;
    default:
        return ZN_STATUS_IO;
    }
}

zn_status_t zn_tcp_tx_write(zn_tcp_tx_t *tx, struct tcp_pcb *pcb, const void *buf,
                            uint32_t len, uint32_t *written) {
    if (written != NULL)
        *written = 0;
    if (tx == NULL || written == NULL || (buf == NULL && len > 0))
        return ZN_STATUS_INVALID;
    if (pcb == NULL)
        return ZN_STATUS_CLOSED;

    uint32_t n = tcp_sndbuf(pcb);
    if (n == 0) {
        // V1 gives EAGAIN here, for len 0 too.
        tx->full++;
        tx->armed = 1;
        return ZN_STATUS_WOULD_BLOCK;
    }
    if (len == 0)
        return ZN_STATUS_OK; // V1 calls tcp_write with 0 bytes, which queues nothing
    if (n > len)
        n = len;

    err_t err = tcp_write(pcb, buf, (u16_t)n, TCP_WRITE_FLAG_COPY);
    if (err == ERR_MEM) {
        // Nothing was queued. Push out what is queued so ACKs can come back,
        // then leave, as V1 with P07 does for a non-blocking socket.
        tx->mem++;
        tx->armed = 1;
        err = tcp_output(pcb);
        tx->last_output_err = (int8_t)err;
        return err == ERR_OK ? ZN_STATUS_WOULD_BLOCK : lwip_status(err);
    }
    if (err != ERR_OK)
        return lwip_status(err);

    tx->accepted += n;
    tx->in_flight += n;
    *written = n;
    // The bytes are queued whatever tcp_output says, so they are never
    // reported as unsent (the V1 difference in tcp_tx.h). Nagle decides
    // whether to send now, as in V1.
    tx->last_output_err = ERR_OK;
    if (tcp_do_output_nagle(pcb))
        tx->last_output_err = (int8_t)tcp_output(pcb);
    return ZN_STATUS_OK;
}

uint32_t zn_tcp_tx_sent(zn_tcp_tx_t *tx, struct tcp_pcb *pcb, uint16_t len) {
    if (tx == NULL)
        return 0;
    uint32_t n = len;
    if (n > tx->in_flight)
        n = tx->in_flight; // never below zero, whatever lwIP reports
    tx->acked += n;
    tx->in_flight -= n;
    uint32_t flags = 0;
    if (n > 0 && tx->in_flight == 0)
        flags |= ZN_TCP_TX_WAKE_DRAINED;
    return flags | wake(tx, pcb);
}

uint32_t zn_tcp_tx_poll(zn_tcp_tx_t *tx, struct tcp_pcb *pcb) {
    if (tx == NULL || pcb == NULL || !tx->armed)
        return 0;
    tx->last_output_err = (int8_t)tcp_output(pcb);
    return wake(tx, pcb);
}

int zn_tcp_tx_drained(const zn_tcp_tx_t *tx) {
    return tx != NULL && tx->in_flight == 0;
}
