import time, zeniba

try:
    zeniba.notify("Post", "Here already")
except OSError as error:
    print(error)
time.sleep_ms(50)
