import zeniba

def end():
    print("over")

zeniba.on_exit(end)
print(zeniba.name())
heard = []
for kind, what in zeniba.events(every=100):
    heard.append((kind, what))
    if kind == zeniba.TICK and len(heard) > 5:
        break
for event in heard:
    print(event)
print(heard[1] == (zeniba.PRESS, zeniba.A), heard[4] == (zeniba.RELEASE, zeniba.UP))
for event in zeniba.events():
    print(event)
