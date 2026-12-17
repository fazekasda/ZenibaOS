/* Control build of the N23 harness: the unpatched lwIP has no
 * dns_flush_all, so resolver.c gets this declaration and harness.c an
 * empty definition. */
void dns_flush_all(void);
