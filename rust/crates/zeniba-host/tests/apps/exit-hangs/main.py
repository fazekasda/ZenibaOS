import time, zeniba

def end():
    print('ending')
    while True:
        pass

zeniba.on_exit(end)
while True:
    time.sleep_ms(20)
