import time, zeniba

time.sleep_ms(20)
zeniba.notify("Post", "Under a page")
time.sleep_ms(11000)
try:
    zeniba.notify("Post", "Still under it")
except OSError as error:
    print(error)
