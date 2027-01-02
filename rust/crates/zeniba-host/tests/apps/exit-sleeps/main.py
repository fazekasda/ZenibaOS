import time, zeniba

def end():
    time.sleep_ms(100)
    print("ended")

zeniba.on_exit(end)
while True:
    time.sleep_ms(20)
