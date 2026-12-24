# Install and play the CTF

How to put the image `tufty2350-ctf` on a badge, start the [Model Citizens CTF](ctf.md) and go back to V1. Everything here comes from the sources and host tests. **Nothing of the present code has run on a badge.** An earlier image did, and [its hotspot start failed](ctf-radio.md). To rehearse a whole game, follow [the rehearsal guide](ctf-rehearsal.md). The image is experimental. Flashing it is the maintainer's decision.

**Warning.** Use this image with no saved Wi-Fi network: rename `wifi.json`, and `wifi.new` if there is one, before you flash ([Back up](#back-up)). The game needs none, and no saved network path of this image has run on a badge. Do not join, save or remove a network in Settings on this image. Before K03 those calls could use more than the whole stack of core 0. They fit now, by a static count ([ctf-flash.md](ctf-flash.md#stack)).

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
3. If the drive has a `wifi.json`, rename it to `wifi.json.off`, and a `wifi.new` to `wifi.new.off`. The image reads only the two old names, so the badge does not join a saved network. The game does not need one. The badge also gets no time from a network.
4. Eject the drive. The badge restarts.

The drive is not the whole badge. Boot apps, preferences, scores and the PIN are on a private volume that flashing does not touch. A badge that still has the stock firmware needs the [stock backup](board-services.md#1-back-up-the-badge) instead, which also copies that volume.

## Flash

1. Hold HOME, press RESET and let go. The drive `RP2350` appears.
2. Copy `ctf/zenibaos-ctf.uf2` to it. The badge restarts by itself.
3. Only on a badge that last ran the stock firmware: in the launcher choose **Storage and recovery**, press A, choose **Format settings volume**, press A, then B three times. This erases the stock LittleFS files, so back them up first.

## Copy the apps

**Warning.** Merge the folders, never replace them. If the drive already has `apps/ctf` or `apps/citizen`, Finder's "Replace" removes the whole folder, with your `settings.json` and every other file in it. Where a `settings.json` exists, do not copy ours over it.

1. In the launcher choose **USB disk mode** and press A.
2. For `ctf` and for `citizen`: if the drive's `apps` folder has no folder of that name, copy the folder from `ctf-drive/apps` whole.
3. If it has one, open both and copy the files into the one on the drive, also those in `www` and `assets`. Leave out `settings.json` if the drive's folder has one.
4. To change your name and contacts, edit `apps/citizen/settings.json` ([citizen-app.md](citizen-app.md#settings)). The copies from the Nix store may be read only on your computer. That does not matter on the drive.
5. Eject the drive. The badge restarts.

The example game has the hotspot name `ParcelDesk-7` on channel 9, all six rounds and messages off. The three phone rounds give 10 points each and the three laptop rounds 30. [The phone example](ctf-phone.example.json) is the same file in phone mode, where you replace `site`. To change the name or channel, edit `apps/ctf/settings.json` ([ctf-settings.md](ctf-settings.md)).

The `ctf` folder of `ctf-drive` has 20 files, 236,693 bytes in all: 19 files of the tree (236,263 bytes) and the example `settings.json` (430 bytes).

## Set the PIN

The PIN protects the message inbox. Set it before you [turn messages on](#turn-messages-on).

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

## Turn messages on

A visitor in the hotspot can leave you a note and a contact on the badge's page, without playing. The example settings have this off. Anyone who holds a badge without a PIN can set one, and whoever sets it can read the messages that are already there. So [set the PIN](#set-the-pin) before you turn messages on.

For one game, turn it on after the start: in Controls choose **Messages** and press A. It shows `on`. A again pauses it.

To have it on at every start, stop the game if one runs, choose **Change settings**, set **Messages** to `yes` and save. Editing `acceptMessages` in `apps/ctf/settings.json` does the same.

The badge's page shows the form under the leaderboard. A phone that had the page open already sees it after **Refresh the leaderboard**. The mailbox keeps up to 50 messages (`capacity` in the settings) until you delete them.

## Play

1. The join screen shows the Wi-Fi code. A player scans it and stays connected to a network without internet.
2. Press A. The player scans the code of the page, takes a nickname and solves the rounds.
3. Press A again to see the network name, key and address as text.
4. For the scores on the badge: press HOME, choose **Model Citizens** and press A. Press B for the games, then DOWN until **Capture the flag** shows, then B. Choose **LEADERBOARD** with DOWN and press B.

The hotspot keeps running while Citizen or the launcher is in front. Two players can be joined at once. For a phone test, follow the checklist in [ctf-bench.md](ctf-bench.md#the-maintainers-test-with-phones).

## Read messages

The name card shows an envelope with the number of messages you have not read. Reading needs no worker and no hotspot.

1. In the launcher choose **Model Citizens** and press A.
2. On the name card press B for the games, UP once to **Inbox**, then B.
3. Enter your PIN with UP, DOWN, A and B, then press C.
4. Choose a message with UP and DOWN and press B. UP and DOWN scroll it, A goes back.
5. To delete an open message press B, then UP. A keeps it.
6. Press C to hide everything. The inbox locks.

[The inbox](ctf-citizen.md#the-inbox) describes every screen.

## Stop

1. Open **CTF Controls** (in the launcher, press A on it).
2. Press B, then A.
3. The result lists sessions, web page, hotspot and worker. If one is not verified, do what the screen says or switch the badge off.

To play again, press HOME, then B and A on CTF Controls. The scores stay. **Reset season** in Controls removes them.

## Go back to V1

1. Stop the game.
2. In **Settings**, **Boot apps**, set the CTF Controls worker to `none` and save. A V1 file from UF2 sha256 `3f8092fb…` on has the fix for the [boot fault](threaded-vm.md#the-parsers-arena) of an app and a worker that load together. No badge has run it, and an older V1 file (`e14e78a3…` and before) still has the fault. So set the foreground slot to `none` too, unless you have tried your V1 file with both.
3. Hold HOME, press RESET and let go.
4. Copy `v1/zenibaos-v1-candidate.uf2` to the drive `RP2350`. The badge restarts.
5. Press RESET twice within a second. The drive appears.
6. For `wifi.json.off`, and for `wifi.new.off` if there is one: if the drive also has a file of that name without `.off`, delete that one, since it comes from a network saved on the CTF image. Then remove `.off` from the name. Without an `.off` file, delete nothing.
7. Eject the drive. The badge restarts and uses your saved networks again.

## What changing images keeps

Both images have the same [partitions](storage.md) and volume formats. The UF2 of either image writes the firmware partition and no volume.

| Data | From V1 to the CTF image | From the CTF image back to V1 |
| --- | --- | --- |
| Apps and files on the drive | Stay | Stay. The folders `apps/ctf` and `apps/citizen` stay too. |
| Saved Wi-Fi networks, under the names `wifi.json.off` and `wifi.new.off` | Stay. The CTF image does not read them. | Stay. V1 reads them again once you rename them back. |
| Boot apps and preferences | Stay | Stay |
| CTF scores, PIN and messages | Stay on the private volume | Stay on the private volume. V1 does not read them. They are back when you flash the CTF image again. |

On V1 there is no CTF: Controls cannot start a game, Citizen says that no CTF runs, and Settings has no **Citizen inbox**. **Format settings volume**, on either image, erases the scores, the PIN and the messages together with the boot apps and preferences.

## If the badge still has CTF Mini

An earlier build of the badge may have a small stand-in app in the folder
`apps/ctf`. Overwrite its files `main.py`, `worker.py` and `app.json` with
those of the full app, and copy all the other files of
[`apps/ctf`](../apps/ctf) too.

If the old full app is in a folder `ctf-disabled` outside `apps`, copy
`ctf-disabled/settings.json` into `apps/ctf` before you start a game. Let it
replace any example file there, and do not copy the `settings.json` of
`ctf-drive` over it. The example's season `hamburg-1` can hide your scores,
if yours has another name, or be refused at the start, if your scores under
that name were given for other points.

If there is no such folder, use the `settings.json` of `ctf-drive` and
[change its values](ctf-settings.md) as you need them.
