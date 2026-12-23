// SPDX-License-Identifier: Apache-2.0
//
// zltest.c for the workflow check, with its files lock under another name:
// nsvctest.c is the port's lock here and counts it.
#define zl_port_files_lock zltest_files_lock
#define zl_port_files_unlock zltest_files_unlock
#include "../../../../../../firmware/runtime/tests/unix/zeniba/zltest.c"
