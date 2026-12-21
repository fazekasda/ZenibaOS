#ifndef FAKE_CYW43_H
#define FAKE_CYW43_H
#include <stdint.h>
#include <stdbool.h>
typedef struct { int itf_state; } cyw43_t;
extern cyw43_t cyw43_state;
#define CYW43_ITF_STA 0
#define CYW43_ITF_AP 1
#define CYW43_THREAD_ENTER do { } while (0);
#define CYW43_THREAD_EXIT do { } while (0);
int cyw43_tcpip_link_status(cyw43_t *self, int itf);
void cyw43_wifi_set_up(cyw43_t *self, int itf, bool up, uint32_t country);
#endif
