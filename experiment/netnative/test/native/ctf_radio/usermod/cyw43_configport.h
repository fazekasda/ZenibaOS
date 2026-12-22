/* CYW43 port configuration for the CTF12 access point test: the values of the
 * N45 service host, with the pins and waits that the driver itself needs. The
 * chip behind it is chip.h. */
#ifndef ZENIBA_CTF_RADIO_CYW43_CONFIGPORT_H
#define ZENIBA_CTF_RADIO_CYW43_CONFIGPORT_H

#include "../../service_host/usermod/cyw43_configport.h"

/* As the image has it: cyw43_t carries the driver's own DHCP server. */
#undef CYW43_NETUTILS
#define CYW43_NETUTILS              (1)
#define CYW43_PRINTF(...)           ((void)0)
#define CYW43_USE_OTP_MAC           (1)
#define CYW43_SLEEP_MAX             (10)
#define CYW43_NUM_GPIOS             (3)
#define CYW43_ARRAY_SIZE(a)         (sizeof(a) / sizeof((a)[0]))
/* The image starts its mDNS responder here, for the station alone. */
void ctr_responder(int itf);
#define CYW43_CB_TCPIP_INIT_EXTRA(self, itf) ctr_responder(itf)
#define CYW43_CB_TCPIP_DEINIT_EXTRA(self, itf) ctr_responder(itf)

#define CYW43_PIN_WL_REG_ON         (23)
#define CYW43_PIN_WL_HOST_WAKE      (24)
void cyw43_hal_pin_config(int pin, int mode, int pull, int alt);
int cyw43_hal_pin_read(int pin);
void cyw43_hal_pin_low(int pin);
void cyw43_hal_pin_high(int pin);
void cyw43_hal_get_mac(int idx, uint8_t mac[6]);
uint32_t cyw43_hal_ticks_ms(void);
void cyw43_delay_ms(uint32_t ms);
void cyw43_schedule_internal_poll_dispatch(void (*func)(void));

#endif
