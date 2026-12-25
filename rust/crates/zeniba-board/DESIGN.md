# zeniba-board: the display

Code: `src/panel.rs`, with the pure part in `zeniba-draw` (`picture.rs`, `backlight.rs`). `zeniba-draw` and not `zeniba-ui`, because an app's frame is what drawing writes, and the compositor builds on drawing.

Nothing here has run on a badge. All times are calculated or estimated.

## What is sent

A `Picture` is a whole frame of 320x240 or 160x120 in RGB565, or a strip of whole rows of 320, each with system rows on top if wanted. The types leave no way to build one of a wrong size. The panel is mounted turned, so it takes the picture column by column, the high byte of a pixel first.

## Transfer

PIO1 puts one byte on GPIO32 to 39 for each rising edge of WR on GPIO30. DMA channel 0 feeds it from two buffers of 3,840 bytes in SRAM, eight whole columns each. While one is sent, the CPU fills the other. The task sleeps until the DMA interrupt. The first buffer is filled before the wait for the tearing signal.

A whole picture waits for the rising edge on GPIO21. After 50 ms without one it is sent anyway and counted. A strip does not wait.

The task must run soon after each buffer ends, 39 times in a whole picture. If it is late, WR pauses and the panel waits. That costs time and nothing else. An executor that runs long work beside this task will miss the 7.5 ms.

## Write cycle and time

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

## A frame in PSRAM

The pixels of a column are 640 bytes apart in a row-major frame, so each is in another line of the XIP cache (8 bytes, 1,024 sets of two lines). The 240 lines of one column fall into 64 sets, which hold 128 of them. Read column by column, every pixel would miss: 76,800 line fills a frame, about 19 ms at an estimated 0.25 us each.

`Picture::columns` reads row by row across the columns of a buffer, so each line is read once: 19,200 fills, about 5 ms a frame. That is about 120 us of the 184 us that a buffer takes on the bus, which leaves too little to convert its 1,920 pixels. So a 320x240 frame in PSRAM will probably be slower than 7.5 ms. If filling a buffer takes longer than sending one, `send` never has to wait for DMA, and the other tasks of its executor stand still for the whole picture. Such a frame needs a yield between buffers in `send` first. Frames belong in SRAM, as the plan says. A 160x120 frame has a quarter of the bytes and reads about 1 ms from PSRAM.

## Flash writes

The flash service masks interrupts and parks core 1 for up to 400 ms. The DMA transfer under way reads SRAM and writes the PIO, which the [DMA admission rule](../../../docs/storage.md#dma-admission-rule) admits. It ends, the FIFO runs empty, and WR stops with chip select low. The panel waits and keeps its picture. The write goes on when the task runs again. That picture may show two halves once, and its time counts the pause.

No DMA of this driver reads flash or PSRAM. A frame in PSRAM is read by the CPU alone. So the driver needs no client of the flash service.

## A dropped future

`send` may be dropped at either wait.

- At the tearing signal nothing is selected. Embassy disarms the pin's interrupt.
- During a transfer, Embassy's `Transfer` aborts the DMA channel when dropped. Then a guard waits until the FIFO and the shift register are empty and raises chip select. The buffers are static, so nothing that DMA read is freed.

The next write also drains the FIFO first. `sleep` and `wake` set their state so that a dropped future leaves the light off or on as the panel is, and the next command keeps the data sheet's waits. After a dropped `wake`, call it again.

## Backlight and sleep

The light is off until a whole picture has been written, as one frame or as strips from the top. Level 0 is off. `sleep` turns the light off and sends DISPOFF and SLPIN. `wake` sends SLPOUT and DISPON and lights again. The panel keeps its memory, and the rail stays on. Between SLPIN and SLPOUT the driver waits 120 ms, and after each of them 5 ms. When to sleep is RS27's.

## For later tasks

`panel.rs` binds `DMA_IRQ_0` and `IO_IRQ_BANK0`. An interrupt can be bound only once in the image, so the first other user of DMA or of an async GPIO wait moves both bindings to a shared place. Both interrupts are enabled on the core that calls `Panel::new`.
