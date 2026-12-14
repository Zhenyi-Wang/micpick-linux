# MicPick Linux receiver

[中文说明](README.zh-CN.md)

> Current version: **v0.1.0** — see [CHANGELOG.md](CHANGELOG.md).

Use an Android phone as a **real microphone** for your Linux desktop over
Bluetooth — fully offline. This is an **unofficial** Linux receiver for
[MicPick](https://github.com/MahdiyDev/MicPick) (which ships Windows-only);
the phone runs the original MicPick APK unchanged, and this project
implements the PC side from the publicly documented
[wire protocol](https://github.com/MahdiyDev/MicPick/blob/main/protocol/PROTOCOL.md).

```
phone (MicPick APK) ──Bluetooth RFCOMM──▶ receiver ──▶ pacat ──▶ null-sink ──▶ virtual-source ──▶ apps
                                         (BlueZ Profile1)        MicPickSink    "MicPick Microphone"
```

![Status panel](docs/screenshots/panel.png)

> **ℹ️ AI-led project.** This project was developed end-to-end by an AI
> agent; the human owner only took part in functional testing and may not
> have the capacity to handle issues or review PRs personally. The
> porting/debugging experience was written down in
> [docs/2026-12-10_porting-pitfalls.md](docs/2026-12-10_porting-pitfalls.md).
> If you hit a problem, please consider forking this repo and working
> through it with your AI assistant before opening an issue.

## Features

- A real system microphone: **MicPick Microphone** works in browsers,
  Discord, OBS — anything that captures audio.
- Phone mic / phone playback audio / mixed stereo, PCM 16–48 kHz.
- Tray icon + status panel: live input level meter, packet/loss counters,
  latency & RTT.
- Phone button → system shortcut: pressing the phone's mic button replays
  a configurable key combo (default `Ctrl+Super`), so any hotkey-driven
  tool (e.g. push-to-talk voice input) can be triggered remotely. Enable
  it, record the combo, and pick hold/tap mode in Settings.
- Start/stop the phone mic, speaker monitor, pause/resume the service —
  all from the tray menu.
- Auto-reconnect with same-session replacement; self-healing when
  bluetoothd restarts (re-registers within seconds).
- Multi-language UI (English, 简体中文) with drop-in language packs.
- Protocol implementation byte-verified against upstream's official test
  vectors (fetched on first test run).

## Requirements

- **Tested on:** Debian 13 (trixie), GNOME 48, Wayland, PipeWire 1.4.
  Should work on any Linux desktop with: BlueZ 5, PipeWire *or*
  PulseAudio, a tray (AppIndicator/KStatusNotifierItem), a Bluetooth
  Classic adapter.
- Python 3.11+ with PyGObject (`python3-gi`) and
  `gir1.2-ayatanaappindicator3-0.1`; `pulseaudio-utils` (pactl/pacat).
  No pip dependencies.
- GNOME users need the AppIndicator extension enabled (Ubuntu ships it;
  vanilla GNOME: install `gnome-shell-extension-appindicator`).
- Phone: Android 8+ with the official MicPick APK.

## Install / uninstall

```bash
git clone https://github.com/<you>/micpick-linux.git
cd micpick-linux
./install.sh      # user-level: systemd service + icons + launcher entry
./uninstall.sh    # to remove
```

## Usage

1. Pair the phone with the computer once (GNOME Settings → Bluetooth).
2. Phone: MicPick app → **Connect** → **Start mic**.
3. Pick **MicPick Microphone** as the input device in any app.

Tray icon: colored logo = connected, grayscale = waiting. The panel
(right-click → *Open status panel*) shows state, format, packets,
latency and a live level meter. *Stop service* pauses receiving while
keeping the GUI; *Quit MicPick* exits for real. The gear button opens
Settings (hotkey bridge + language); extra languages are drop-in files
in `i18n/`.

## Updating

The Settings window can check for new releases and update in place. An
in-app update requires a clean git checkout: it runs `git pull --ff-only`
and restarts the service (the phone mic briefly disconnects).

Manual update:

```bash
git pull
systemctl --user restart micpick-receiver
```

## Docs

- [Porting pitfalls](docs/2026-12-10_porting-pitfalls.md) — the traps hit
  while building this: BlueZ `RegisterProfile` uint16 channel gotcha,
  pairing agents, bluetoothd restart handling, PipeWire
  `module-pipe-source` flakiness, Wayland raise/position limits.
- [Phone-button hotkey bridge](docs/2026-12-14_mobile-button-hotkey-bridge.md)
  — why ydotool can't be used (voxtype filters injection keyboards), the
  uinput device design, stuck-modifier guards, and the GNOME shortcut
  loading gotcha.

## Troubleshooting

**The phone button does nothing in my hotkey tool (voxtype, keyd, …).**
The bridge injects keys through a uinput keyboard created at runtime
(`MicPick Virtual Keyboard`, `root:input 0660`). Tools that read
`/dev/input` directly can only open it if the user they run as is in the
`input` group — physical keyboards usually look fine because the login
session grants them an ACL, which later-created virtual devices never get.
Add yourself to the group and **fully log out and back in** (restarting
the service is not enough; a stale session keeps the old groups):

```bash
sudo usermod -aG input "$USER"
```

Verify afterwards with `voxtype doctor` ("Input: N of N input devices
readable") or `test -r /dev/input/event*`. Compositor-driven shortcuts
(GNOME/KDE global hotkeys) are not affected. Details and a no-logout
workaround: [hotkey bridge notes](docs/2026-12-14_mobile-button-hotkey-bridge.md).

**Audio arrives late, in chunks, and the tail plays ~2× longer than you spoke.**
Phones share a single 2.4 GHz radio between Wi-Fi and Bluetooth Classic. On a
crowded 2.4 GHz network the RFCOMM stream can fall well below the ~96 KB/s
that 48 kHz mono PCM needs, so audio arrives in bursts and the tail drains
slowly. While streaming, connect the phone to a 5 GHz Wi-Fi network or turn
its Wi-Fi off. This is phone-side radio sharing — the receiver, PipeWire and
the PC's own network are not involved.

## Tests

```bash
python3 test_protocol.py
```

Decodes and byte-for-byte re-encodes all 13 official upstream test
vectors (downloaded on first run), plus stream resync checks.

## Known limitations

- PCM16 only; OPUS is declined during negotiation (the phone falls back).
- No Windows-side voice processing (rumble filter / mic boost) — plain
  passthrough.
- Receiver is "Phase 2" per the protocol spec: statistics only, no
  jitter buffer / PLC (a small bounded queue drops oldest on backlog).
- Hotkey bridge, hold mode: the combo stays pressed while the phone
  streams, so avoid typing on the physical keyboard meanwhile. A missed
  release is guarded by the max-hold timeout (120 s default).

## License & credits

This code is released under the [MIT License](LICENSE). It is an
independent implementation of the publicly documented MicPick protocol —
no upstream code is included (the upstream repository carries no
license, so its test vectors are downloaded at runtime rather than
redistributed, and the icon here is original artwork). MicPick belongs to
its respective owner; this project is unofficial and not affiliated.
The [Chinese README](README.zh-CN.md) carries the same notice.
