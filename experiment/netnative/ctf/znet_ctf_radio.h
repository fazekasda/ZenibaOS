// SPDX-License-Identifier: Apache-2.0
//
// The radio of the CTF image (task CTF12): a WPA2 access point beside the
// station of the network service. Only tufty2350-ctf and its bench build compile
// it, with ZNR_HOTSPOT_ONLY (firmware/runtime/znet_radio.h).
//
// Who has the radio. The network service drives the station, as in every image.
// The radio runtime (znet_radio_*.c) drives only the access point. This file is
// the switch between them. While the access point has the radio, engaged is true:
//
//   zrb_retire()   the first one takes the station off the air and publishes
//                  that. The access point then has an interface epoch of its own,
//                  and each teardown makes another, so its listeners end.
//   zrb_publish()  puts that epoch and the next sequence number into what the
//                  radio rules report, and tells the HTTP transport the address.
//                  Once the rules report the radio off, the station machine gets
//                  the interface back, off. It joins nothing by itself: the
//                  wearer selects Reconnect, or the badge wakes or restarts.
//
// Who may use it. Only the worker of the package folder "ctf" may claim. On
// every step core 0 looks whether the holder still runs. One that ended, crashed
// or was told to stop loses the claim, and the access point goes down, whether or
// not it cleaned up itself.
//
// Down means that the radio chip has no power (zrb_radio_off()). Everything that
// ends the service takes the radio down first. If that cannot be shown, the badge
// reboots with the chip's power off (znr_port_reboot()).
//
// Everything here runs on core 0. The exception is znr_port_may_claim(), which
// reads the calling core's own package.

#ifndef ZENIBA_ZNET_CTF_RADIO_H
#define ZENIBA_ZNET_CTF_RADIO_H

#include <stdbool.h>
#include <stdint.h>

// Clients the access point takes at once: two players, a visitor and one spare.
#define ZNRC_CLIENTS 4u

// What the network service lends.
typedef struct {
    // Leaves the station's network, drops its configuration and publishes both.
    void (*station_off)(void);
    // Gives the station machine the interface back, off, after this epoch and
    // sequence number.
    void (*station_resume)(uint32_t epoch, uint32_t sequence);
    // The interface has a new epoch, or an address (network order, 0 for none).
    void (*interface)(uint32_t epoch, uint32_t address);
    // The last published epoch and sequence number.
    void (*published)(uint32_t *epoch, uint32_t *sequence);
} znrc_port_t;

typedef struct {
    uint32_t engagements;   // times the access point took the radio
    uint32_t orphans;       // claims taken from an instance that ended
    uint32_t failed_starts; // board starts that failed; the radio stays unused
} znrc_stats_t;

// With the network service: at the end of its start, and at the beginning of its
// stop. The stop returns only with the radio off.
void znrc_start(const znrc_port_t *port);
void znrc_stop(void);

// Once per service step, before the station is observed.
void znrc_step(void);

// The access point has the radio, or is taking it. The station is not observed.
bool znrc_engaged(void);

znrc_stats_t znrc_stats(void);

// The runtime (ctf12-runtime-radio.patch): prints msg on the USB console and
// resets the chip. It does not return.
void zeniba_reboot(const char *msg, uint32_t len) __attribute__((noreturn));

#endif // ZENIBA_ZNET_CTF_RADIO_H
