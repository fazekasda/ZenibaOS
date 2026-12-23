/* CYW43 port configuration for the N45 production service host test.
 *
 * The production station and scan leaves include the pinned driver's
 * cyw43.h, so cyw43_t, the CYW43_* values and the prototypes are the
 * driver's. The test's fake driver lives in usermod/nsvctest.c. Its lock is
 * recursive, like pendsv_suspend() on the badge, because the service and the
 * driver enter it around calls that take it again. */
#ifndef ZENIBA_SERVICE_HOST_CYW43_CONFIGPORT_H
#define ZENIBA_SERVICE_HOST_CYW43_CONFIGPORT_H

/* The RP2 port's cyw43_configport.h includes extmod/cyw43_config_common.h,
 * which brings py/mperrno.h; the production service includes cyw43.h before
 * it uses MP_EINVAL and the other errno values. */
#include "py/mperrno.h"

#define CYW43_LWIP                  (1)
#define CYW43_NETUTILS              (0)
#define CYW43_USE_SPI               (1)

void znsvc_lock_enter(void);
void znsvc_lock_exit(void);
#define CYW43_THREAD_ENTER          znsvc_lock_enter();
#define CYW43_THREAD_EXIT           znsvc_lock_exit();
#define CYW43_THREAD_LOCK_CHECK
/* The netnative image's wait hook (firmware/runtime/zeniba_cyw43_hook.c and
 * experiment/netnative/patches/cyw43-event-hook.patch); the fake driver's
 * waits run it. */
void zeniba_cyw43_event_hook(void);
#define CYW43_EVENT_POLL_HOOK       zeniba_cyw43_event_hook()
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
