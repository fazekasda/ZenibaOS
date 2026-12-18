/* N50: the network around the DHCP server, shared by harness.c and diff.c.
 *
 * One lwIP instance with IP-layer netifs. Every netif's output goes to a
 * queue. The harness injects DHCP requests as IPv4/UDP packets into a
 * netif's input and reads the server's replies back from the queue.
 */
#ifndef ZENIBA_DHCP_WIRE_H
#define ZENIBA_DHCP_WIRE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "lwip/netif.h"

/* The AP netif has the server address 192.168.4.1/24, the station netif
 * 10.0.0.5/24. Client netifs start without an address. */
#define WIRE_CLIENTS 4
extern struct netif wire_ap, wire_sta, wire_client[WIRE_CLIENTS];

/* The 64-bit millisecond clock of the server (DHCPS_TICKS_MS64). lwIP and
 * mp_hal_ticks_ms see its low 32 bits, as on the device. */
extern uint64_t now_ms;

/* lwIP init and netif setup. Call once. */
void wire_init(void);
/* Drops everything queued. */
void wire_clear(void);

/* Sends payload from src:68 to dst:67, as IPv4 in host order, into the
 * input of n. */
void wire_inject(struct netif *n, uint32_t src, uint32_t dst, const uint8_t *payload, size_t len);

/* One packet a netif sent. */
typedef struct {
    struct netif *from;
    uint32_t src, dst;
    uint16_t sport, dport;
    size_t len;
    uint8_t data[1500];
} wire_packet_t;

/* Number of queued packets and the i-th. */
int wire_count(void);
const wire_packet_t *wire_get(int i);

/* Delivers queued packets between the AP and client netifs, as the radio
 * would, until none is left, and runs lwIP timers once. Packets the AP sends
 * go to every client netif; packets a client sends go to the AP. */
void wire_pump(void);

/* Advances the clock by ms in 100 ms steps, running timers and the pump. */
void wire_advance(uint32_t ms);

/* ---- DHCP messages ------------------------------------------------------- */

#define MSG_DISCOVER 1
#define MSG_OFFER 2
#define MSG_REQUEST 3
#define MSG_DECLINE 4
#define MSG_ACK 5
#define MSG_NAK 6
#define MSG_RELEASE 7
#define MSG_INFORM 8

#define SERVER_IP 0xc0a80401u /* 192.168.4.1 */
#define POOL_IP(i) (0xc0a80410u + (uint32_t)(i))

typedef struct {
    uint8_t b[600];
    size_t len;
} msg_t;

/* A BOOTREQUEST from mac with the cookie and message type, xid set. */
void msg_new(msg_t *m, const uint8_t mac[6], uint8_t type, uint32_t xid);
/* Appends option code, length and data. */
void msg_opt(msg_t *m, uint8_t code, uint8_t len, const void *data);
void msg_opt32(msg_t *m, uint8_t code, uint32_t v);
/* Appends END. */
void msg_end(msg_t *m);
void msg_ciaddr(msg_t *m, uint32_t ip);

/* A reply as parsed from a queued packet. */
typedef struct {
    bool valid;
    uint8_t op, type;
    uint32_t xid, ciaddr, yiaddr, siaddr;
    uint8_t chaddr[16];
    bool has_mask, has_router, has_dns, has_lease, has_server;
    uint32_t mask, router, dns, lease, server;
    int option_count;
    bool sname_file_zero;
} reply_t;

/* Parses the DHCP payload of p. valid is false when it is not one. */
reply_t reply_parse(const wire_packet_t *p);

uint32_t get32(const uint8_t *p);
void put32(uint8_t *p, uint32_t v);

#endif
