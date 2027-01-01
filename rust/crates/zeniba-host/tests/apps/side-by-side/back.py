import time

from shared import say

time.sleep_ms(50)
for n in range(3):
    say("tock", n)
    time.sleep_ms(100)
print("no end of line", end="")
