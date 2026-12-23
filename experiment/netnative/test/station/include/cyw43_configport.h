/* CYW43 port configuration for the N22 station harness.
 *
 * station.c includes the pinned driver's own cyw43.h, so cyw43_t, the
 * CYW43_* values and the prototypes are the driver's. This file supplies
 * what the RP2 port would: the lwIP netif, no netutils DHCP server, and the
 * thread lock, which here is the harness's fake port lock. */
#ifndef ZENIBA_STATION_HOST_CYW43_CONFIGPORT_H
#define ZENIBA_STATION_HOST_CYW43_CONFIGPORT_H

#define CYW43_LWIP                  (1)
#define CYW43_NETUTILS              (0)
#define CYW43_USE_SPI               (1)

void harness_lock_enter(void);
void harness_lock_exit(void);
#define CYW43_THREAD_ENTER          harness_lock_enter();
#define CYW43_THREAD_EXIT           harness_lock_exit();
#define CYW43_THREAD_LOCK_CHECK
#define CYW43_SDPCM_SEND_COMMON_WAIT
#define CYW43_DO_IOCTL_WAIT

/* errno values of the MicroPython port (extmod/cyw43_config_common.h
 * maps them to MP_E*, the newlib values). */
#define CYW43_EPERM                 (1)
#define CYW43_EIO                   (5)
#define CYW43_EINVAL                (22)
#define CYW43_ETIMEDOUT             (110)

#define CYW43_HAL_PIN_MODE_INPUT    (0)
#define CYW43_HAL_PIN_MODE_OUTPUT   (1)
#define CYW43_HAL_PIN_PULL_NONE     (0)
#define CYW43_HAL_MAC_WLAN0         (0)
#define CYW43_PIN_WL_REG_ON         (23)

void harness_pin_low(int pin);
#define cyw43_hal_pin_low(pin)      harness_pin_low(pin)

#ifndef MIN
#define MIN(a, b) ((a) < (b) ? (a) : (b))
#endif

#endif
