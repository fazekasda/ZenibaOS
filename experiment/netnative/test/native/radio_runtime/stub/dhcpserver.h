// Host stub of the N50 DHCP server interface (N88 test): the instance, its
// status and the calls. The test defines the calls and their failure modes.
#ifndef RADIO_RUNTIME_TEST_DHCPSERVER_H
#define RADIO_RUNTIME_TEST_DHCPSERVER_H

#include "lwip/ip_addr.h"

typedef struct dhcp_server_t {
    int status;
    int pcbs;
    uint32_t ip;
    uint32_t nm;
} dhcp_server_t;

void dhcp_server_init(dhcp_server_t *d, ip_addr_t *ip, ip_addr_t *nm);
void dhcp_server_deinit(dhcp_server_t *d);
int dhcp_server_status(const dhcp_server_t *d);

#endif
