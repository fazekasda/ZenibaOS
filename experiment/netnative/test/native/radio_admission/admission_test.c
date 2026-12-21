/* N91: station admission (firmware/runtime/znet_radio_admission.c) alone.
 *
 * Each scenario runs in its own process, because the admission word is one
 * process-global state: admission_test <scenario>. The race scenarios run the
 * other side inside the compare-and-swap window through ZNR_ADM_RACE_POINT (see
 * hook_seam.h), so each interleaving is ordered, not timed. The last scenario
 * runs real threads on both sides, and checks mutual exclusion with a
 * sequentially consistent Dekker-style pair of counters.
 *
 * Synthetic data only. */

#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "znet_radio_admission.h"

static int failed;
#define CHECK(x)                                                                 \
    do {                                                                         \
        if (!(x)) {                                                              \
            failed++;                                                            \
            fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x);                 \
        }                                                                        \
    } while (0)

/* ---- the race seam -------------------------------------------------------------- */

/* The action run once inside the next admission window, or NULL. It is cleared
 * before it runs, so a call it makes cannot fire it again. */
static void (*race_action)(void);

void adm_race_hook(void) {
    if (race_action != NULL) {
        void (*fn)(void) = race_action;
        race_action = NULL;
        fn();
    }
}

static int finish(const char *name) {
    if (failed == 0) {
        printf("ok   %s\n", name);
        fflush(stdout);
    }
    return failed;
}

/* ---- sequential contract ------------------------------------------------------------ */

static int s_radio_then_settings_refused(void) {
    CHECK(znr_adm_radio_begin());
    CHECK(znr_adm_radio_active());
    CHECK(!znr_adm_settings_enter());     /* Settings waits out the transition */
    CHECK(znr_adm_settings_count() == 0);
    znr_adm_radio_end();
    CHECK(!znr_adm_radio_active());
    CHECK(znr_adm_settings_enter());      /* and runs once it has ended */
    znr_adm_settings_leave();
    return finish("radio_then_settings_refused");
}

static int s_settings_then_radio_refused(void) {
    CHECK(znr_adm_settings_enter());
    CHECK(znr_adm_settings_count() == 1);
    CHECK(!znr_adm_radio_begin());        /* the radio waits out the Settings call */
    CHECK(!znr_adm_radio_active());
    CHECK(znr_adm_settings_count() == 1); /* the refusal changed nothing */
    znr_adm_settings_leave();
    CHECK(znr_adm_settings_count() == 0);
    CHECK(znr_adm_radio_begin());
    znr_adm_radio_end();
    return finish("settings_then_radio_refused");
}

static int s_settings_nests(void) {
    CHECK(znr_adm_settings_enter());
    CHECK(znr_adm_settings_enter());      /* a call made inside another call */
    CHECK(znr_adm_settings_count() == 2);
    CHECK(!znr_adm_radio_begin());
    znr_adm_settings_leave();
    CHECK(znr_adm_settings_count() == 1);
    CHECK(!znr_adm_radio_begin());        /* one count still holds the station */
    znr_adm_settings_leave();
    CHECK(znr_adm_settings_count() == 0);
    CHECK(znr_adm_radio_begin());
    znr_adm_radio_end();
    return finish("settings_nests");
}

static int s_leave_without_enter_is_noop(void) {
    znr_adm_settings_leave();
    znr_adm_settings_leave();
    CHECK(znr_adm_settings_count() == 0);
    CHECK(!znr_adm_radio_active());
    CHECK(znr_adm_radio_begin());         /* not wedged: the radio still runs */
    znr_adm_radio_end();
    return finish("leave_without_enter_is_noop");
}

static int s_radio_admission_idempotent(void) {
    CHECK(znr_adm_radio_begin());
    CHECK(znr_adm_radio_begin());         /* a transition that is still running */
    CHECK(znr_adm_stats().radio_admitted == 1);
    CHECK(!znr_adm_settings_enter());
    znr_adm_radio_end();
    CHECK(!znr_adm_radio_active());
    znr_adm_radio_end();                  /* ending with nothing held does nothing */
    CHECK(!znr_adm_radio_active());
    return finish("radio_admission_idempotent");
}

static int s_refusal_changes_nothing(void) {
    CHECK(znr_adm_radio_begin());
    for (int i = 0; i < 5; ++i) {
        CHECK(!znr_adm_settings_enter());
    }
    CHECK(znr_adm_radio_active());
    CHECK(znr_adm_settings_count() == 0);
    znr_adm_radio_end();
    CHECK(znr_adm_stats().settings_refused == 5);
    return finish("refusal_changes_nothing");
}

static int s_refusal_contract(void) {
    zwn_err_t e;
    memset(&e, 0x5a, sizeof e);
    znr_adm_settings_refuse(&e);
    CHECK(e.kind == ZWN_E_WIFI);
    CHECK(e.err == 0);
    CHECK(e.len > 0 && e.len < sizeof e.text);
    CHECK(e.text[e.len] == 0);            /* the text is complete, not cut */
    CHECK(strstr(e.text, "changing its network") != NULL);

    zwn_outcome_t o;
    memset(&o, 0x5a, sizeof o);
    znr_adm_settings_refuse_outcome(&o);
    CHECK(o.state == ZWN_REFUSED);
    CHECK(o.interrupted == 0);
    CHECK(o.reason_len == e.len);
    CHECK(memcmp(o.reason, e.text, e.len) == 0);
    return finish("refusal_contract");
}

static int s_stats_count(void) {
    CHECK(znr_adm_radio_begin());         /* radio_admitted 1 */
    CHECK(!znr_adm_settings_enter());     /* settings_refused 1 */
    CHECK(!znr_adm_settings_enter());     /* settings_refused 2 */
    znr_adm_radio_end();
    CHECK(znr_adm_settings_enter());      /* settings_admitted 1 */
    CHECK(!znr_adm_radio_begin());        /* radio_refused 1 */
    znr_adm_settings_leave();
    znr_adm_stats_t s = znr_adm_stats();
    CHECK(s.radio_admitted == 1);
    CHECK(s.radio_refused == 1);
    CHECK(s.settings_admitted == 1);
    CHECK(s.settings_refused == 2);
    return finish("stats_count");
}

/* ---- deterministic races -------------------------------------------------------------- */

static void settings_enter_in_window(void) {
    /* Runs between the radio's check and its swap: Settings takes the station. */
    CHECK(znr_adm_settings_enter());
}

static void radio_begin_in_window(void) {
    CHECK(znr_adm_radio_begin());
}

/* The radio checks an empty station, Settings takes it in the window, and the
 * radio's swap is lost: the radio must now be refused, not admitted over Settings. */
static int s_race_settings_in_radio_window(void) {
    race_action = settings_enter_in_window;
    CHECK(!znr_adm_radio_begin());
    CHECK(znr_adm_settings_count() == 1);
    CHECK(!znr_adm_radio_active());
    CHECK(race_action == NULL);
    znr_adm_settings_leave();
    CHECK(znr_adm_radio_begin());
    znr_adm_radio_end();
    return finish("race_settings_in_radio_window");
}

/* Settings checks an empty station, the radio takes it in the window, and the
 * Settings swap is lost: the Settings call must be refused and hold no count. */
static int s_race_radio_in_settings_window(void) {
    race_action = radio_begin_in_window;
    CHECK(!znr_adm_settings_enter());
    CHECK(znr_adm_radio_active());
    CHECK(znr_adm_settings_count() == 0);
    CHECK(race_action == NULL);
    znr_adm_radio_end();
    CHECK(znr_adm_settings_enter());
    znr_adm_settings_leave();
    return finish("race_radio_in_settings_window");
}

/* ---- real threads ----------------------------------------------------------------------- */

#define ROUNDS 20000
#define WORKERS 3

/* The radio side has one owner at a time: the adapter's serial lock serializes its
 * entries, so the workers take this mutex around each radio transition. */
static pthread_mutex_t radio_mu = PTHREAD_MUTEX_INITIALIZER;
static atomic_int radio_in;     /* 1 while a radio transition is admitted */
static atomic_int settings_in;  /* the number of Settings calls admitted */
static atomic_int violations;
static atomic_int radio_ok;
static atomic_int settings_ok;

/* A worker preempted while it holds admission must not starve the other side's
 * fixed loop: on one CPU the Settings workers could spend all ROUNDS refused in
 * one time slice. So each side keeps trying past ROUNDS until it has been
 * admitted once, up to a hard cap, and a refused worker yields only past ROUNDS.
 * The first ROUNDS attempts stay a hot loop, because that race is what catches a
 * broken exclusion. */
#define KEEP_TRYING(i, ok) ((i) < ROUNDS || (atomic_load(&(ok)) == 0 && (i) < 100 * ROUNDS))

static void *radio_worker(void *arg) {
    (void)arg;
    for (int i = 0; KEEP_TRYING(i, radio_ok); ++i) {
        pthread_mutex_lock(&radio_mu);
        bool admitted = znr_adm_radio_begin();
        if (admitted) {
            atomic_store(&radio_in, 1);
            if (atomic_load(&settings_in) != 0) {
                atomic_fetch_add(&violations, 1);
            }
            atomic_fetch_add(&radio_ok, 1);
            atomic_store(&radio_in, 0);
            znr_adm_radio_end();
        }
        pthread_mutex_unlock(&radio_mu);
        if (!admitted && i >= ROUNDS) {
            sched_yield();
        }
    }
    return NULL;
}

static void *settings_worker(void *arg) {
    (void)arg;
    for (int i = 0; KEEP_TRYING(i, settings_ok); ++i) {
        if (znr_adm_settings_enter()) {
            atomic_fetch_add(&settings_in, 1);
            if (atomic_load(&radio_in) != 0) {
                atomic_fetch_add(&violations, 1);
            }
            atomic_fetch_add(&settings_ok, 1);
            atomic_fetch_sub(&settings_in, 1);
            znr_adm_settings_leave();
        } else if (i >= ROUNDS) {
            sched_yield();
        }
    }
    return NULL;
}

static int s_concurrent_exclusion(void) {
    pthread_t r[WORKERS], s[WORKERS];
    for (int i = 0; i < WORKERS; ++i) {
        CHECK(pthread_create(&r[i], NULL, radio_worker, NULL) == 0);
        CHECK(pthread_create(&s[i], NULL, settings_worker, NULL) == 0);
    }
    for (int i = 0; i < WORKERS; ++i) {
        pthread_join(r[i], NULL);
        pthread_join(s[i], NULL);
    }
    CHECK(atomic_load(&violations) == 0);
    CHECK(atomic_load(&radio_ok) > 0);     /* both sides got the station */
    CHECK(atomic_load(&settings_ok) > 0);
    CHECK(znr_adm_settings_count() == 0);  /* every count given back */
    CHECK(!znr_adm_radio_active());
    return finish("concurrent_exclusion");
}

/* ---- table ------------------------------------------------------------------------------ */

typedef int (*scenario_fn)(void);
static const struct {
    const char *name;
    scenario_fn fn;
} scenarios[] = {
    {"radio_then_settings_refused", s_radio_then_settings_refused},
    {"settings_then_radio_refused", s_settings_then_radio_refused},
    {"settings_nests", s_settings_nests},
    {"leave_without_enter_is_noop", s_leave_without_enter_is_noop},
    {"radio_admission_idempotent", s_radio_admission_idempotent},
    {"refusal_changes_nothing", s_refusal_changes_nothing},
    {"refusal_contract", s_refusal_contract},
    {"stats_count", s_stats_count},
    {"race_settings_in_radio_window", s_race_settings_in_radio_window},
    {"race_radio_in_settings_window", s_race_radio_in_settings_window},
    {"concurrent_exclusion", s_concurrent_exclusion},
};

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: admission_test <scenario>\n");
        return 2;
    }
    for (size_t i = 0; i < sizeof scenarios / sizeof scenarios[0]; ++i) {
        if (strcmp(argv[1], scenarios[i].name) == 0) {
            if (scenarios[i].fn() != 0) {
                fprintf(stderr, "FAIL scenario %s\n", argv[1]);
                return 1;
            }
            return 0;
        }
    }
    fprintf(stderr, "unknown scenario %s\n", argv[1]);
    return 2;
}
