import time

start = time.ticks_ms()
print("computing")
while time.ticks_diff(time.ticks_ms(), start) < 400:
    pass
print("done")
