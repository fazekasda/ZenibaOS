// SPDX-License-Identifier: Apache-2.0
//
// Internal header of the trust anchor reader (network plan row N34). Only
// firmware/net and its host tests include it. It is not part of the network
// ABI in net_abi.h.
//
// The reader loads the TLS trust anchor /system/ca.der from the public
// volume into caller storage, and gates TLS on the badge clock. It replaces
// V1 zeniba_shell.Shell.read_trust and the clock check at the start of
// zeniba_net.Service._step. The TLS client (N35, N36) hands the loaded bytes
// to Mbed TLS; this file never parses a certificate beyond its outer shape.
//
// Volume. The reader uses the volume the profile storage adapter
// (profile_vfs.h, N18) has attached: the same mount generation, the same
// GC root and the same single transaction slot, so a trust read and a
// profile save never interleave. zt_load() begins a profile transaction,
// checks before each VFS call that the generation is unchanged and that
// ZPV_ROOT still holds the attached object, and ends the transaction before
// it returns. Like the profile adapter it names the file from the volume's
// root ("/ca.der"), so the volume's current directory cannot redirect it.
//
// Reading. V1 read_trust stats the file, ignores it when it is larger than
// ZT_MAX bytes, and otherwise reads at most ZT_MAX bytes. zt_load() does
// the same, then reads one byte more and compares the count with the stat
// size. A file that grew or shrank between the stat and the read is
// ZT_CHANGED and nothing is kept. V1 would keep the bytes it read; any
// difference is a file being rewritten during boot, and failing closed only
// costs one retry.
//
// Changed files. A loaded anchor records the mount generation. Detaching the
// volume (USB disk mode, quiesce) advances it, after which zt_current()
// reports the anchor stale and the caller loads the file again. While the
// volume stays attached the anchor is a snapshot, as in V1, which reads the
// file once when the network service starts.
//
// Form. Mbed TLS takes the anchor through MicroPython's
// SSLContext.load_verify_locations in V1. The pinned binding treats any
// data that contains "-----BEGIN " before its first NUL byte as PEM and
// passes one byte more, the terminating NUL; everything else goes to the
// parser as DER. The reader keeps that rule: ZT_FORM_PEM anchors carry the
// NUL after their bytes and zt_parse_len() includes it. A DER anchor must
// have the outer shape of an X.509 certificate: a SEQUENCE whose content is
// exactly a SEQUENCE, a SEQUENCE and a BIT STRING. Bytes after the outer
// SEQUENCE are kept and passed on, because the pinned Mbed TLS parses only
// the first certificate of a DER buffer and ignores the rest. Long length
// forms of one to four bytes are accepted, minimal or not, as Mbed TLS
// accepts them. Anything else is ZT_INVALID.
//
// ZT_OK is not certificate validation. The shape check looks at four tags
// and their lengths only; it never decodes names, keys, dates, extensions
// or the signature, and PEM content is not checked at all. ZT_OK means only
// that the bytes may be handed to Mbed TLS. The TLS client (N35, N36) must
// parse the anchor with Mbed TLS and fail closed: a parse failure, an empty
// chain or any result other than ZT_OK from zt_load() or zt_current() ends
// the transfer as ERR_TLS with no request sent and never falls back to an
// unverified connection. V1 reports a parse failure the same way.
//
// Errors. Results are a small enum. Nothing returned or kept carries the
// path, a name, file content or exception text; the only diagnostic is the
// OSError number of the last failed VFS call. On every result except ZT_OK
// the anchor's bytes are zeroed and its length is 0.
//
// V1 mapping for N36. V1 checks the clock when a transfer starts and
// reports ERR_CLOCK with no socket. A missing, oversized, unreadable or
// unparsable anchor reaches the handshake in V1 and ends as ERR_TLS
// (load_verify_locations raises before any request is sent).
//
//   zt_clock_check  ZT_CLOCK                       -> ERR_CLOCK
//   zt_load         ZT_MISSING, ZT_TOO_LARGE,
//                   ZT_INVALID, ZT_CHANGED, ZT_EIO,
//                   ZT_ENOMEM, ZT_ENODEV, ZT_ESTALE -> ERR_TLS
//   zt_current      ZT_ESTALE, ZT_MISSING           -> load again, then as above
//
// ZT_EBUSY means a profile transaction is open; the caller retries on a
// later step. V1 has no such case because it reads synchronously.

#ifndef ZENIBA_NET_TRUST_H
#define ZENIBA_NET_TRUST_H

#include <stddef.h>
#include <stdint.h>

// V1 zeniba_shell.TRUST_MAX.
#define ZT_MAX 4096
// V1 zeniba_net.MIN_UTC_YEAR. The stock image resets the always-on timer to
// 2021 on a hard reset, so any earlier year means the clock is unset.
#define ZT_MIN_UTC_YEAR 2025

typedef enum {
    ZT_OK = 0,
    ZT_MISSING = 1,   // no /system/ca.der, or nothing loaded
    ZT_TOO_LARGE = 2, // the stat size is above ZT_MAX
    ZT_INVALID = 3,   // empty, or not the outer shape of a DER certificate
    ZT_CHANGED = 4,   // the read count differs from the stat size
    ZT_EIO = 5,       // a VFS call failed
    ZT_ENOMEM = 6,    // MicroPython could not allocate
    ZT_ENODEV = 7,    // no attached volume, or ZPV_ROOT holds another object
    ZT_ESTALE = 8,    // the volume was detached or reattached
    ZT_EBUSY = 9,     // a profile transaction is open
    ZT_EINVAL = 10,   // bad argument
    ZT_CLOCK = 11,    // the clock is before ZT_MIN_UTC_YEAR
} zt_result_t;

typedef enum {
    ZT_FORM_NONE = 0,
    ZT_FORM_DER = 1,
    ZT_FORM_PEM = 2,
} zt_form_t;

// Caller storage, for example one static anchor per service. der has room
// for one probe byte past ZT_MAX, which also holds the PEM terminator.
typedef struct {
    uint8_t der[ZT_MAX + 1];
    uint16_t len;        // file bytes, 0 unless loaded
    uint8_t form;        // zt_form_t
    uint32_t generation; // mount generation at load; 0 when not loaded
    int last_errno;      // OSError number of the last failed VFS call, or 0
} zt_anchor_t;

// Reads /system/ca.der into a. Any earlier content is erased first.
zt_result_t zt_load(zt_anchor_t *a);

// ZT_OK when a holds an anchor loaded under the current mount generation,
// ZT_ESTALE when the volume was detached or reattached since, ZT_MISSING
// when nothing is loaded.
zt_result_t zt_current(const zt_anchor_t *a);

// The byte count Mbed TLS must be given: len, plus the NUL for PEM.
size_t zt_parse_len(const zt_anchor_t *a);

// Zeroes the bytes and forgets the anchor.
void zt_clear(zt_anchor_t *a);

// ZT_CLOCK when utc_year is before ZT_MIN_UTC_YEAR, else ZT_OK. The caller
// reads the year right before the check, as V1 does at transfer start.
zt_result_t zt_clock_check(int utc_year);

// The DER shape check alone, for tests and for N36. Returns ZT_OK or
// ZT_INVALID.
zt_result_t zt_der_shape(const uint8_t *der, size_t len);

// The form V1's binding would pick for these bytes.
zt_form_t zt_form_of(const uint8_t *data, size_t len);

#endif
