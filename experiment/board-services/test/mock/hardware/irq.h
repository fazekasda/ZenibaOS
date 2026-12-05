// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>

#define IO_IRQ_BANK0 21u

void irq_set_enabled(unsigned num, bool enabled);
