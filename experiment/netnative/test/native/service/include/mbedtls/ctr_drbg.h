#ifndef FAKE_MBEDTLS_CTR_DRBG_H
#define FAKE_MBEDTLS_CTR_DRBG_H
#include <stddef.h>
typedef struct { int x; } mbedtls_ctr_drbg_context;

void mbedtls_ctr_drbg_init(mbedtls_ctr_drbg_context *ctx);
typedef struct mbedtls_entropy_context mbedtls_entropy_context;
int mbedtls_ctr_drbg_seed(mbedtls_ctr_drbg_context *ctx, int (*f_entropy)(void *, unsigned char *, size_t), void *p_entropy, const unsigned char *custom, size_t len);
void mbedtls_ctr_drbg_free(mbedtls_ctr_drbg_context *ctx);
int mbedtls_ctr_drbg_random(void *ctx, unsigned char *output, size_t len);
#endif
