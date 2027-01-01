import time

from shared import say

for n in range(3):
    say("tick", n)
    time.sleep_ms(100)
