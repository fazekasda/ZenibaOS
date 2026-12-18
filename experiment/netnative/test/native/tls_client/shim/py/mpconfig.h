/* N35 and N36 test shim (copy of tls_bio/shim). The pinned extmod/mbedtls/mbedtls_config_common.h includes
 * py/mpconfig.h only to read MICROPY_PY_SSL_DTLS, which the rp2 port leaves
 * off. The host tests and the Arm compile use the pinned rp2 configuration
 * unchanged with this file in place of the MicroPython headers. */
#ifndef ZN_TEST_MPCONFIG_SHIM_H
#define ZN_TEST_MPCONFIG_SHIM_H
#define MICROPY_PY_SSL_DTLS (0)
#endif
