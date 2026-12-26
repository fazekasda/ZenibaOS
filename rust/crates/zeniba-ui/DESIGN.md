# zeniba-ui: the compositor

Code: `src/compositor.rs`, `src/notices.rs`, `src/frame.rs`. Pure: no clock, lock or allocator. Nothing here has run.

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
- A notice over a process that draws is sent alone as a strip. When it ends, the saved rows are sent. Without PSRAM the notice stays until the next frame.
- If no frame was ever sent, a notice lies over the blank screen, and black rows replace it.
- A page is sent in six strips after the process has stopped. When it closes, the frame is sent again. Until a frame that was asked for has come, the page stays.
- When a page closes and there is no frame and none is coming, the screen goes blank.
- When a process ends and no page is up, the panel keeps its last picture. Its frame is not read again.

## Pages

There is one page of each rank at most, and the most urgent one is shown: a restart after a fault, then an error, then "not responding". A second one of a rank is refused. The others wait. "Not responding" goes away with its process and is refused without one.

`Stop` leaves the page up until the supervisor calls `end`. The other answers close it at once. HOME closes a page if the page gives it an answer.

## Notices

- They wait in a queue: three of the system and one of each background process. A full queue answers `Busy`, and so does a background process within 10 seconds of its last accepted one.
- The oldest goes first and stays 5 seconds from when it is on the panel. One that was never on the panel is still dropped 60 seconds after it was accepted.
- While a page is up they wait. One that is up then is hidden and its time goes on. One that waits for 60 seconds is dropped.

## Buttons

A press belongs to the picture that the wearer saw.

- The app gets buttons once its own frame is on the panel. A process that never presents gets none, so an app that waits for a button before its first `present` waits for ever. The author guide must say it.
- A page gets them with its last strip. Until then the wearer has not seen it, and a press was meant for the app.
- The app gets them again when its frame has been sent again.
- An event is routed by its own time, so one that is handled late still goes to what was up then. A press from the time of an earlier process reaches no app: each frame on the panel is known by its process id, and a slot comes back to a generation only after 4 billion.
- A notice leaves the buttons to the app. HOME never reaches an app. A release goes to whoever got the press. Where a page took a press of HOME, its release goes nowhere.

## For later tasks

| Task | May call |
| --- | --- |
| RS31, the supervisor | `start`, `lend` (at `present` and after a pause), `end` at any time, `show_page`, `withdraw`, `button`, `notify`. It carries out `Order::Pause` within 100 ms and `Order::Resume`, and it ends the process after `Answer::Stop` |
| RS33, the modules | Nothing directly. `present` and `zeniba.notify` reach the compositor through the supervisor and the display task |
| RS80, the executors | `next`, `deadline` and `Job`, on core 0, from the one task that owns the panel |

The supervisor clears the frame before a new process gets it. A page over a process that never presented takes that frame and shows it when it closes.

RS33, in the author guide: an app gets no button before its first `present`.

Repeats of held buttons are not routed yet. They need `Router::repeat` of the router that the compositor holds.
