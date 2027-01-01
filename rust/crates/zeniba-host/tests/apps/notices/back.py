import zeniba

zeniba.notify("Post", "One letter")
try:
    zeniba.notify("Post", "Another")
except OSError as error:
    print(error)
