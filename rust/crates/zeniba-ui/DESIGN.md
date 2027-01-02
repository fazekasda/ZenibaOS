# zeniba-ui: the compositor

Code: `src/compositor.rs`, `src/notices.rs`, `src/frame.rs`, `src/pages.rs`, `src/task.rs`. Pure: no clock, lock or allocator. The task that runs it on the badge is `zeniba-image/src/display.rs`. Nothing here has run.

## Shape

One thread owns the `Compositor` and the panel. Events come in as calls. `next` hands out one order at a time: send a picture, pause the foreground process, or let it go on. A send borrows the compositor, so no call can change anything while it lasts. An event that happens during a send, the end of a process too, waits for the end of the send.

## Who holds what

| Memory | Holder |
| --- | --- |
| The app's frame (`Frame`) | The process while it draws. The compositor while it waits in `present` or is paused: `lend` moves the value in, `Order::Resume` and `end` move it out. So nobody reads a frame that is being drawn |
| The strip, 40 rows in SRAM | The compositor. A notice, a part of a page or the rows to restore, one at a time |
| The saved rows, 40 rows, may lie in PSRAM | The compositor. A copy of the top of the last frame that was sent |

A page is never stored: it draws any strip of itself again. No app has a way to the strip or the saved rows. The system never writes a frame.

The low resolution is saved doubled, as the panel shows it, so there is one format.

PSRAM cannot be read during a flash change. The change stops core 0 with its interrupts off and parks core 1, so the thread that owns the panel does not run then. It has to stay on core 0. No DMA of the panel reads PSRAM.

A frame must lie in SRAM. `Panel::send` does not yield while it fills from PSRAM.

## The panel

- A frame that is lent is sent whole, with the notice over its top rows, and then the process goes on.
- A notice over a process that draws is sent alone as a strip. When it ends, the saved rows are sent. Without PSRAM it stays until another picture is sent over it. For an app that never draws again that may be never.
- If no frame was ever sent, a notice lies over the blank screen, and black rows replace it.
- A page is sent in six strips after the process has stopped. When it closes, the frame is sent again. Until a frame that was asked for has come, the page stays.
- When a page closes and there is no frame and none is coming, the screen goes blank.
- When a process ends and no page is up, the panel keeps its last picture. Its frame is not read again.

## Pages and notices

Plain: a title, the facts, and what each button does.

| Page | A | B | HOME |
| --- | --- | --- | --- |
| Error: app, class, message, file and line | Restart | Close | Close |
| Not responding | Wait | Stop | no answer: ends the app |
| Restarted after a fault: code, core, uptime, addresses, text of the record | Continue | | Continue |

HOME gives the answer that loses nothing, but on "Not responding", where it ends the app as anywhere. Text is kept in the value and cut to its size, 32 bytes of a name, 48 of a class, 256 of a message and 64 of a file name. A cut shows as three dots. Text of an app is only drawn: a `\n` breaks the line, and other control characters are blocks.

A notice is the name of the sender, which the system gives, and two lines of up to 25 characters.

## What the wearer can trust

An app can draw any picture into its own frame, a copy of a notice or a page too. The system has no pixel that an app cannot draw. What an app cannot do is remove, cover or change a real notice or page, and it never gets HOME. So a notice over an app is not proof of who sent it, but a real one cannot be hidden, and HOME always reaches the system.

## Order of pages

There is one page of each rank at most, and the most urgent one is shown: a restart after a fault, then an error, then "not responding". A second one of a rank is refused. The others wait. "Not responding" goes away with its process and is refused without one.

`Stop` leaves the page up until the supervisor calls `end`. The other answers close it at once. HOME closes a page if the page gives it an answer.

## Notices

- They wait in a queue: three of the system and one of each background process. A full queue answers `Busy`, and so does a background process within 9.9 seconds of its last accepted one, counted at the times that the senders give. It is 9.9 and not 10 so that a loop of 10 seconds is never refused for a tick that comes a little early, and the gate and the queue take it from one constant, `BACKGROUND_EVERY_US`. A sender that has to answer at once asks a `Gate` of the background process first, which applies the same two rules, and hands the time of the acceptance on.
- The oldest goes first and stays 5 seconds from when it is on the panel. One that was never on the panel is still dropped 60 seconds after it was accepted.
- While a page is up they wait. One that is up then is hidden and its time goes on. One that waits for 60 seconds is dropped.

## Buttons

A press belongs to the picture that the wearer saw.

- The app gets buttons once its own frame is on the panel. The image lends a black frame to an app when it starts, so this needs no `present` of the app.
- A page gets them with its last strip. Until then the wearer has not seen it, and a press was meant for the app.
- The app gets them again when its frame has been sent again.
- An event is routed by its own time, so one that is handled late still goes to what was up then. This reaches back over one change of the picture: to what was up before the present one. An older event goes to nobody. A press from the time of an earlier process reaches no app: each frame on the panel is known by its process id, and a slot comes back to a generation only after 4 billion.
- A notice leaves the buttons to the app. HOME never reaches an app. A release goes to whoever got the press. Where a page took a press of HOME, its release goes nowhere.

## Picture of the screen

`screen_row` makes one row of what the panel shows, from the frame, the notice or the page. It does not read the panel. It answers `Unavailable` for a row of an app that draws or has ended, except the top rows that are saved, and for rows that a send has not reached yet. A caller that needs the whole screen of an app has to take all rows between two orders, while the process waits in `present`. Nothing does that yet: RS36 needs a way to hold one `present` back.

## The task on core 0

`zeniba-image/src/display.rs` owns the panel, the buttons and the compositor. `src/task.rs` says what goes over its three channels:

- **Commands** in.
- **Events** out: what the task asks and answers, the answers of pages with their rank and the number that the page was shown with, refused starts and pages, and frames that come back. The task waits while this channel is full, so none is lost.
- **Input** out: button events of the app and HOME. The task does not wait on this channel: an input that finds it full is lost, except a release and a press of HOME that names an app, which `Releases` keeps and sends before anything newer. A release arrives if and only if its press did, except when the app ended while the button was held. Each names a process, and a release goes with its press, so the reader drops what is for a process that is no longer in front. A button names the app whose frame got it. HOME names what the wearer saw: the app whose frame was on the panel, or the app of the "not responding" page on it, and no process when neither was there, as on a page that has been answered, and then it ends nothing (`home_ends`). So a HOME before the first picture of a new app is on the panel does not end that app: nothing of it was there to be seen.

Whoever sends commands has to read the events. **Never await the send of a command without receiving events at the same time.** The task may be waiting to hand out an event, and then it takes no command: both sides would wait for ever.

It never holds a job while it waits for anything but the panel. Between two sends it takes the commands that have come.

| Step | Time |
| --- | --- |
| Wait for the tearing signal, a whole frame only | up to 50 ms |
| A whole frame | 7.37 ms |
| A strip of 40 rows | 1.23 ms |
| A flash change in between | up to 400 ms |

- **Pause.** The order goes out as soon as the send under way has ended, before the first strip of the page. The 100 ms of the supervisor start when it reads it. The strips follow when the frame is lent.
- **Watchdog.** The loop beats before each command and order and at least every 20 ms. The longest step, a send with a flash change in it, is under 0.5 s. The limit of the party is 3 s. An event channel that stays full for that long restarts the badge. That is no watch over the supervisor: one that hangs leaves a single `Pause` unread, which does not fill the channel. It needs its own party of the watchdog (RS31).
- **Buttons.** While a frame is sent their events wait in the debouncer. Each is routed by its own time.

The strip is 25 KB of SRAM. The saved rows are the first 25 KB of the PSRAM.

## For later tasks

| Task | May call |
| --- | --- |
| RS31, the supervisor | `start`, `lend` (at `present` and after a pause), `end` at any time, `show_page`, `withdraw`, `button`, `notify`. It carries out `Order::Pause` within 100 ms and `Order::Resume`, and it ends the process after `Answer::Stop`. It has its own party of the watchdog |
| RS33, the modules | Nothing directly. `present` and `zeniba.notify` reach the compositor through the supervisor and the display task |
| RS80, the executors | `next`, `deadline` and `Job`, on core 0, from the one task that owns the panel |

The supervisor clears the frame before a new process gets it. A process that has not called `draw.frame` when a page comes leaves that cleared frame to the display. It is shown when the page closes, and the process gets buttons from then on.

Repeats of held buttons are not routed yet. They need `Router::repeat` of the router that the compositor holds.
