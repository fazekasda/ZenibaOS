/* N91: the race seam of znet_radio_admission.c. Included before the admission
 * source (cc -include), so the admission's ZNR_ADM_RACE_POINT() calls the test's
 * hook inside each compare-and-swap window. The test defines adm_race_hook. */
#ifndef ADM_HOOK_SEAM_H
#define ADM_HOOK_SEAM_H

void adm_race_hook(void);
#define ZNR_ADM_RACE_POINT() adm_race_hook()

#endif
