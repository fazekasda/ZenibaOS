# Install and play the CTF

How to put the image `tufty2350-ctf` on a badge, start the [Model Citizens CTF](ctf.md) and go back to V1. Everything here comes from the sources and host tests. **Nothing has run on a badge.** The image is experimental. Flashing it is the maintainer's decision.

**Warning.** Do not remove a saved Wi-Fi network in Settings on this image. That call can use more than core 0's 12,288 bytes of stack and overwrite memory ([ctf-flash.md](ctf-flash.md#stack), task CTF21). To remove one, edit `wifi.json` on the USB drive.

## Build

On your computer, in the repository:

```sh
nix build .#tufty2350-ctf -o ctf
nix build .#ctf-drive -o ctf-drive
nix build .#tufty2350-v1-candidate -o v1
sha256sum ctf/*.uf2 v1/*.uf2
```

## Back up

1. Press RESET twice within a second. The badge shows up as a USB drive.
2. Copy everything on the drive into a folder on your computer.
3. Eject the drive. The badge restarts.

The drive is not the whole badge. Boot apps, preferences, scores and the PIN are on a private volume that flashing does not touch. A badge that still has the stock firmware needs the [stock backup](board-services.md#1-back-up-the-badge) instead, which also copies that volume.

## Flash

1. Hold HOME, press RESET and let go. The drive `RP2350` appears.
2. Copy `ctf/zenibaos-ctf.uf2` to it. The badge restarts by itself.
3. Only on a badge that last ran the stock firmware: in the launcher choose **Storage and recovery**, press A, choose **Format settings volume**, press A, then B three times. This erases the stock LittleFS files, so back them up first.

## Copy the apps

1. In the launcher choose **USB disk mode** and press A.
2. Copy the two folders in `ctf-drive/apps` into the drive's `apps` folder. You get `apps/ctf`, with `www` and `settings.json` in it, and `apps/citizen`, with `settings.json`.
3. If you already have your own `settings.json` in one of them, do not overwrite it.
4. To change your name and contacts, edit `apps/citizen/settings.json` ([citizen-app.md](citizen-app.md#settings)). The copies from the Nix store may be read only on your computer. That does not matter on the drive.
5. Eject the drive. The badge restarts.

The example game has the hotspot name `ParcelDesk-7` on channel 9, three rounds (`lease`, `cache`, `route`) and messages off. To change the name or channel, edit `apps/ctf/settings.json` ([ctf-settings.md](ctf-settings.md)).

## Set the PIN

The PIN protects the message inbox. This image has no way to send a message yet, but set it now.

1. In the launcher choose **Settings**, press A.
2. Choose **Citizen inbox**, press A.
3. **Set PIN** is selected. Press A.
4. Enter 4 to 8 presses of UP, DOWN, A and B. Then press C.
5. Enter the same presses again and press C. The page says `PIN saved.`
6. Press HOME.

Do not use a PIN that matters elsewhere ([what it protects](ctf-mailbox.md#what-the-pin-protects)).

## Start

1. In the launcher choose **CTF Controls**. Press B. This starts the worker.
2. Press A. Controls opens.
3. Choose **Start game**, press A. The question names the hotspot and the channel.
4. Press UP. A start can take 30 seconds.

No game starts by itself, also not after a restart.

## Play

1. The join screen shows the Wi-Fi code. A player scans it and stays connected to a network without internet.
2. Press A. The player scans the code of the page, takes a nickname and solves the rounds.
3. Press A again to see the network name, key and address as text.
4. For the scores on the badge: press HOME, choose **Model Citizens** and press A. Press B for the games, then DOWN until **Capture the flag** shows, then B. Choose **LEADERBOARD** with DOWN and press B.

The hotspot keeps running while Citizen or the launcher is in front. Two players can be joined at once. For a phone test, follow the checklist in [ctf-bench.md](ctf-bench.md#the-maintainers-test-with-phones).

## Stop

1. Open **CTF Controls** (in the launcher, press A on it).
2. Press B, then A.
3. The result lists sessions, web page, hotspot and worker. If one is not verified, do what the screen says or switch the badge off.

To play again, press HOME, then B and A on CTF Controls. The scores stay. **Reset season** in Controls removes them.

## Go back to V1

1. Stop the game.
2. If CTF Controls is set in **Settings**, **Boot apps**, set it to None there and save.
3. Hold HOME, press RESET and let go.
4. Copy `v1/zenibaos-v1-candidate.uf2` to the drive `RP2350`.

## What changing images keeps

Both images have the same [partitions](storage.md) and volume formats. The UF2 of either image writes the firmware partition and no volume.

| Data | From V1 to the CTF image | From the CTF image back to V1 |
| --- | --- | --- |
| Apps and files on the drive, `wifi.json` | Stay | Stay. The folders `apps/ctf` and `apps/citizen` stay too. |
| Boot apps and preferences | Stay | Stay |
| CTF scores, PIN and messages | Stay on the private volume | Stay on the private volume. V1 does not read them. They are back when you flash the CTF image again. |

On V1 there is no CTF: Controls cannot start a game, Citizen says that no CTF runs, and Settings has no **Citizen inbox**. **Format settings volume**, on either image, erases the scores, the PIN and the messages together with the boot apps and preferences.
