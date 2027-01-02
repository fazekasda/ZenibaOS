# zeniba-board

## The display

Code: `src/panel.rs`, with the pure part in `zeniba-draw` (`picture.rs`, `backlight.rs`). `zeniba-draw` and not `zeniba-ui`, because an app's frame is what drawing writes, and the compositor builds on drawing.

Nothing here has run on a badge. All times are calculated or estimated.

### What is sent

A `Picture` is a whole frame of 320x240 or 160x120 in RGB565, or a strip of whole rows of 320, each with system rows on top if wanted. The types leave no way to build one of a wrong size. The panel is mounted turned, so it takes the picture column by column, the high byte of a pixel first.

### Transfer

PIO1 puts one byte on GPIO32 to 39 for each rising edge of WR on GPIO30. DMA channel 0 feeds it from two buffers of 3,840 bytes in SRAM, eight whole columns each. While one is sent, the CPU fills the other. The task sleeps until the DMA interrupt. The first buffer is filled before the wait for the tearing signal.

A whole picture waits for the rising edge on GPIO21. After 50 ms without one it is sent anyway and counted. A strip does not wait.

The task must run soon after each buffer ends, 39 times in a whole picture. If it is late, WR pauses and the panel waits. That costs time and nothing else. An executor that runs long work beside this task will miss the 7.5 ms.

### Write cycle and time

At 250 MHz the PIO divider is 6: two PIO cycles of 24 ns make one byte, 48 ns.

| ST7789V data sheet, 8080 parallel | Minimum | Here |
| --- | ---: | ---: |
| Write cycle | 66 ns | **48 ns** |
| WR high, WR low | 15 ns each | 24 ns |
| Data setup, data hold | 10 ns each | 24 ns |

The write cycle is shorter than the data sheet allows. It is kept because the vendor driver and V1 run this panel with it (their 44 MHz limit). Within the data sheet the divider would be 8.5, a byte 68 ns and a frame 10.4 ms, over the target. `config::LCD_PIO_MAX_HZ` is the one place to change.

Calculated, not measured:

- A whole picture, either resolution: 153,600 bytes x 48 ns = 7.37 ms.
- A strip of 40 rows: 1.23 ms.
- Left of 7.5 ms: 127 us, or 3.3 us for each change of buffer. The FIFO and the shift register cover about 0.4 us of each change.

### A frame in PSRAM

The pixels of a column are 640 bytes apart in a row-major frame, so each is in another line of the XIP cache (8 bytes, 1,024 sets of two lines). The 240 lines of one column fall into 64 sets, which hold 128 of them. Read column by column, every pixel would miss: 76,800 line fills a frame, about 19 ms at an estimated 0.25 us each.

`Picture::columns` reads row by row across the columns of a buffer, so each line is read once: 19,200 fills, about 5 ms a frame. That is about 120 us of the 184 us that a buffer takes on the bus, which leaves too little to convert its 1,920 pixels. So a 320x240 frame in PSRAM will probably be slower than 7.5 ms. If filling a buffer takes longer than sending one, `send` never has to wait for DMA, and the other tasks of its executor stand still for the whole picture. Such a frame needs a yield between buffers in `send` first. Frames belong in SRAM, as the plan says. A 160x120 frame has a quarter of the bytes and reads about 1 ms from PSRAM.

### Flash writes

The flash service masks interrupts and parks core 1 for up to 400 ms. The DMA transfer under way reads SRAM and writes the PIO, which the [DMA admission rule](../../../docs/storage.md#dma-admission-rule) admits. It ends, the FIFO runs empty, and WR stops with chip select low. The panel waits and keeps its picture. The write goes on when the task runs again. That picture may show two halves once, and its time counts the pause.

No DMA of this driver reads flash or PSRAM. A frame in PSRAM is read by the CPU alone. So the driver needs no client of the flash service.

### A dropped future

`send` may be dropped at either wait.

- At the tearing signal nothing is selected. Embassy disarms the pin's interrupt.
- During a transfer, Embassy's `Transfer` aborts the DMA channel when dropped. Then a guard waits until the FIFO and the shift register are empty and raises chip select. The buffers are static, so nothing that DMA read is freed.

The next write also drains the FIFO first. `sleep` and `wake` set their state so that a dropped future leaves the light off or on as the panel is, and the next command keeps the data sheet's waits. After a dropped `wake`, call it again.

### Backlight and sleep

The light is off until a whole picture has been written, as one frame or as strips from the top. Level 0 is off. `sleep` turns the light off and sends DISPOFF and SLPIN. `wake` sends SLPOUT and DISPON and lights again. The panel keeps its memory, and the rail stays on. Between SLPIN and SLPOUT the driver waits 120 ms, and after each of them 5 ms. When to sleep is RS27's.

### For later tasks

`IO_IRQ_BANK0` is bound in `src/irq.rs`, and the next user of a pin interrupt adds its handler there. `panel.rs` still binds `DMA_IRQ_0`: the first other user of DMA moves it to a shared place too. Both interrupts are enabled on the core that calls `Panel::new`.

## Buttons

Code: `src/buttons.rs`, with the pure part in `zeniba-core/src/input`: debouncing, repeat and routing. `zeniba-core` and not `zeniba-ui`, because the board already depends on it and the supervisor posts button events. Nothing here has run on a badge.

### Edges and times

The handler of `IO_IRQ_BANK0` is ours. For each button pin with an edge latch it reads the latches, clears them, reads the level and the time, and reads the latches again. The events wait in the debouncer, behind a critical section, until `Buttons::next` takes them. The future sleeps until an edge or until a level that waits has lasted 2 ms. Nothing polls.

Embassy's `wait_for_any_edge` was not used. It clears a pin's latches when the next wait starts and gives no time, so the task would read the time and the level when it gets to run. A press and its release while the task is busy would be lost, and so would one that fell between two waits.

Times are 64-bit microseconds, so a button held or left alone for any time behaves as after a second.

### Interrupts off during flash changes

A sector erase has interrupts off for up to 400 ms. The vector table is another one then, so the button handler cannot run and does not have to lie in SRAM. The latches remember that there were edges, not when. Before it turns interrupts on again, the flash service has the latches that are set then serviced, with the time at which interrupts went off, read while they were off. A level recorded by then is judged only up to then. A pin without a latch did not change, and later edges are judged as usual.

| While interrupts are off | Result |
| --- | --- |
| Pressed, still held afterwards | Kept, timed at the late interrupt |
| Released, the press had lasted 2 ms before | Both kept. The release is timed late |
| Released, the press had not lasted 2 ms before | Dropped |
| Pressed and released, or bounced | Dropped: both latches say nothing of how long |

A whole tap inside one erase is lost. A press during one erase and its release during the next one is lost too, when less than 2 ms lie between the two. No way of reading the pins without interrupts could time it, and Embassy's wait would lose it too.

### Latency

Calculated, not measured. The time of an edge is read in the handler, a few microseconds after the edge: interrupt entry, the tearing signal's handler and the latch reads, more with cold XIP cache lines. An event is ready 2 ms after its edge, then waits for the task to run. So the receiver gets it after 2 ms and as long as its executor takes to give way.

### A late receiver

Each button holds 8 events. When they are full the oldest whole tap is dropped and counted, so a release always has its press.

### For RS29 and RS31

`Router` gives a release to whoever got the press. HOME goes to the system, and the type of an app's buttons has no HOME. `end_app` forgets the presses of an app that ended. `Repeats` repeats the buttons that a receiver asks for, after 400 ms and then every 120 ms, V1's times. There is no long press: no task of the plan needs one.

## RESET

RESET pulls the RUN pin and resets the chip. `reset::take_kind` says why the chip started: power on, button, double tap, watchdog or software. A crash resets through the watchdog and counts as software. Its record says more.

The mark of a first tap is `POWMAN.CHIP_RESET.DOUBLE_TAP`. A RUN reset keeps it and a loss of power clears it (RP2350 data sheet). It is not in the memory that `fault.rs` and `watchdog.rs` use. V1's vendor driver uses the same bit. It is set only after a single RESET, and cleared at once after any other start. The watchdog's feeder clears it 1 s after the clock starts, within its 50 ms. If a flash change has interrupts off at the 1 s mark, the mark of a first RESET is cleared up to about 400 ms later. The feeder is an exception, so blocking work at the start does not make the window longer. A watchdog or software reset is therefore never a tap. A second tap before `main` sets the mark, a short time after the reset, is not seen.

The boot ROM treats a double tap of RUN itself only if `BOOT_FLAGS1.DOUBLE_TAP` is set in OTP (`varm_boot_path.c` of pico-bootrom-rp2350). Then it uses the same bit, so a second tap within our second would start the USB bootloader. Stock firmware and V1 reach their disk mode with a double tap on the tested badge, which shows that its OTP does not have the bit ([session 2](../../../docs/evidence/v1-hw-session-2-report.md), H4.04). Nothing here reads or writes OTP.

To check on a badge: whether a plain power on also sets `HAD_RUN_LOW`. It would then be logged as a RESET, and one quick RESET after it would be a double tap. The other way round is not tried: whether `HAD_POR` is left set after a RESET is not known either, and a rule that reads both could stop every double tap.

A debugger's reset (`SYSRESETREQ`) may show as a RESET or a double tap, because the bits of an earlier one stay.

## Clock and I2C

Code: `src/i2c.rs`, with the pure part in `zeniba-core`: `calendar.rs` (dates, offset, system time), `pcf85063a.rs` (the chip) and `i2c.rs` (addresses). Nothing here has run on a badge.

### The bus

I2C0 on GPIO4 and 5 at 400 kHz, with the pins' pull-ups on. One driver behind an async lock: `Bus` takes an `Address` for each transfer, and an `Address` can never be the clock chip's `0x51` or a reserved one. `ClockPort` talks to the clock chip only. `start` needs a `panel::Rail`, which only a started panel hands out, so the rail of GPIO41 is on and settled. `I2C0_IRQ` is enabled on the core that calls `start`, which has to be core 0.

### Bounds and a stuck line

From Embassy's source at the pinned revision:

- The write part and the read part of a transfer each end after 5 ms. A clock stretched without end gives `Timeout`.
- A dropped future, also by that limit, aborts the controller, which sends a STOP. The next transfer waits two byte times for the controller to disable, else it fails with `Timeout`, and then drops the old abort.
- SCL low before a transfer gives `Stuck` at once if the controller is idle: without a clock nothing can free the bus. After a timeout with SCL still low the controller cannot end its abort, so the next transfer is a `Timeout` and not `Stuck`.
- SDA low before a transfer: Embassy gives nine clocks and a STOP on the pins, then tries once more, else `Stuck`.

### A success that is checked

Embassy's `Ok` is not enough (`embassy-rp/src/i2c.rs` at the pinned revision):

- `wait_stop_det` waits for `STOP_DET`, which is cleared only after such a wait. After a missing acknowledge it returns when it sees the abort, and clears the flag, most likely before the STOP has gone out. The flag then stays. A timeout or a dropped future can leave it too. The next write would return `Ok` with its bytes still in the FIFO, and the `setup` after it would disable the controller in the middle. The data sheet names no way to clear `STOP_DET` but its clear register and `IC_CLR_INTR`; it does not say that disabling clears it.
- It reads the abort source and then `STOP_DET`. A missing acknowledge on the last byte can fall between the two reads, and the next `setup` throws it away.

So every transfer of `Bus` and `ClockPort` goes through one helper, under the lock. Before: it waits until the controller is idle and reads `IC_CLR_STOP_DET`. The flag may still be set after that, for example by the STOP that frees SDA, which is why the second part is the one that counts. After `Ok`: it waits until the controller is idle and reads `IC_TX_ABRT_SOURCE`. Anything there is an error. Each wait ends after 5 ms with an abort and `Timeout`. A future that is dropped leaves nothing for the next transfer to trust: it starts with the first wait again. The helper can go when Embassy fixes both points.

A transfer that fits the 16-byte FIFO goes on while interrupts are off in a flash change. All transfers of the clock fit.

### The clock chip

The chip keeps UTC, on its own cell supply or the rail. `pcf85063a.rs` lists the control bits. At the start of the badge a chip that is stopped, in test mode or in 12-hour mode is reset by software, which marks its time as not set, and `CAP_SEL` is written back. A reset also clears the offset register, which nothing here sets. If the write of `CAP_SEL` fails after the reset, nothing restores it: the next start sees a running clock. The bit then stays at 7 pF until something writes it. A `Control_1` with a bit that always reads as 0 is an error and resets nothing. A time with the oscillator-stop flag is not set. A set writes all seven time registers in one transfer and reads them back, at most 2 s later.

### System time

`SystemClock` learns only from a chip reading or a verified set and counts on with the monotonic timer. A time before 2025 is not set. The RP2350's always-on timer is not needed: the chip keeps the time through resets and power loss, and the monotonic timer counts while the badge runs. If RS27 uses a sleep that stops that timer, it reads the chip again on waking.

The monotonic timer follows the 12 MHz crystal, the chip its own 32 kHz crystal. Neither was measured. With typical tolerances of some tens of ppm each they differ by about 5 s a day at worst (estimate). Reading the chip once an hour (`READ_AGAIN_MS`) keeps that within a quarter of a second, far below the chip's whole seconds. A new reading may set the system time back by up to about a second. Nothing reads again yet: the task that shows or checks the time does.

### To check on a badge

A read, a set and the read-back, the software reset, what the pins do with a device that holds a line, and whether the rail time of 50 ms is enough for the chip to answer.

## Power and lights

Code: `src/power.rs` and `src/lights.rs`, with the pure part in `zeniba-core/src/power.rs`. Nothing here has run on a badge.

### Readings

`Power` owns the converter and uses it blocking: a conversion takes about 2 us, so a battery reading of two channels takes some 40 us (calculated). Each channel gets one conversion that is thrown away and then eight. The converter stays on, which costs about 150 uA by Embassy's note, until `Power` is dropped. RS27 decides whether sleep drops it.

The voltage is 2 x 1.1 V x cell / reference. A reference outside 1000 to 1800 counts gives no voltage.

### Battery

The percentage is an estimate from a short curve of our own, rounded from commonly published one-cell LiPo figures at light load. It has not been compared with this cell. With USB present the voltage is the charger's, so there is no percentage: `Battery::OnUsb`. Charge status is a pin of the radio chip and is not read here.

There is no filter. A reading is a mean of eight conversions. Load makes the voltage sag, and how long a filter would have to be depends on measurements on a badge. Whoever shows a gauge should read at its own pace and can add one then.

### USB power

GPIO12 without a pull. `usb_changed` waits for a level through `IO_IRQ_BANK0`, so nothing polls, and a change that still holds when the call starts is seen. One that goes and comes back between two calls is missed. It does not debounce.

### Rear lights

GPIO0 to 3 on PWM slices 0 and 1, 250 MHz / 65535 = 3.8 kHz. The compare value is the square of the level. With all four at 0 the slices are stopped and `Lights` holds the pins as outputs driven low, as V1 does. Dropping `Lights` leaves them so. Between the two states the pins change owner within some microseconds, in which they float or are held low by the pull-down. Nothing here drives them before `Lights::new`: until then they are held low by the pull-down of reset.

### To check on a badge

Both readings against a meter, the reference's counts, which way the light sensor counts, the pin of USB power with and without a cell, and the lights.

## Executors

Each core has its thread executor and, above it, an interrupt executor at priority P2 (`src/executors.rs`). Core 0 runs the display on the interrupt executor, so that a process on the thread executor cannot make it miss the 7.5 ms. Core 1 runs the background processes there, and a job below them on the thread executor. The owner of the background processes rests when a job waits or the thread executor has been silent for 250 ms.

Either core can wake any task of the other, also by chance: setting a timer wakes what else is due in the one queue. So both cores take their FIFO interrupt (`src/core1.rs`). The watchdog has a party for the thread executor and for the interrupt executor of each core.

After a restart by a fault, the watchdog's included, the app in front is not started by itself, as it is the likely cause. A background program is, until the safe start.

The image fills both stacks with a mark at the start, and each core reads how deep its own has been. A mark is a lower bound, as a large frame whose lowest part stays unwritten can be missed. The 4 KB that `rust/boot-check` wants free cover that.

`rust/boot-check` boots this, first with no program: the display on the interrupt executor, the tasks at rest and the four parties of the watchdog. It also boots the image with short timers on core 1 (feature `timers`), with which core 1 wakes tasks of core 0 all the time, and the image that loads an app in each place from the drive (feature `test-app`). In the emulator, with programs set by hand, these have run: loading, slices, a program that fails and its restart from the error page, a failing background program, a program that does not answer (page, pause, Stop), HOME on a running app and a job beside busy programs. The boot check also has an app that reads a button, a notice of a background app and `on_exit` at HOME. The Wait answer, a full outbox and a process that draws have not run. No badge has run this.

`rust/boot-check m1` (features `m1` and `m1-job`, `boot/m1.py`) runs `rust/apps/hello` and `rust/apps/ticker`, ends the programs of `boot/stops/` with HOME at several moments, and times a fixed job on core 1 with an idle system and beside two busy programs. Only these images log the times of HOME and of the end of the process. CI does not run it.

A button edge names the process that was in front at the press, HOME the app that the wearer saw, and an answer the serial of its page. The supervisor task drops an input for another process and an answer for an old page. An app in front is lent the frame, black, when it starts: no button goes to it before a picture of it is on the panel. A restart that is refused is said in a notice.

A notice of a background app is answered at once. The image asks a gate, which refuses while one waits or within 9.9 s of the last, and the compositor counts the same 9.9 s from the time that the gate gave, so it does not refuse what the app was told is taken.
