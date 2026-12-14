# Pitfalls from porting MicPick to Linux (2026-12-10)

Field notes from building this receiver. Each entry cost real debugging
time; keep them in mind when porting Bluetooth-profile apps to a
BlueZ 5 / PipeWire / GNOME(Wayland) desktop.

## BlueZ

1. **`RegisterProfile`'s `Channel` option must be a D-Bus *uint16*
   (`q` in GLib variant syntax).** Passing `'u'` (uint32) makes
   bluetoothd **silently drop the option**: the call still succeeds, but
   the generated SDP record's Protocol Descriptor List contains a bare
   L2CAP entry **without the RFCOMM layer**. The phone then finds the
   service, fails to open an RFCOMM socket, and shows
   `read failed, socket might closed or timeout, read ret: -1`.
   *How to debug:* neither bluetoothd's log nor `sdptool` reveals this —
   capture the SDP **response** with `btmon` and read the
   Protocol Descriptor List.
2. **First connection requires completed pairing, which requires a
   registered Bluetooth agent.** The MicPick app uses (in)secure RFCOMM;
   an unpaired device triggers bonding on every connect. With no agent
   to confirm SSP, bonding fails in a loop
   (`bonding_failed status 14` in bluetoothd debug log) and the phone
   retries forever. GNOME's agent is not always registered — the
   reliable fallback is `bluetoothctl` → `agent NoInputNoOutput` →
   `default-agent`.
3. **Restarting bluetoothd wipes every profile registration**, including
   externally registered ones. Watch `org.freedesktop.DBus`
   `NameOwnerChanged` for `org.bluez` and re-run `RegisterProfile`
   afterwards; the phone re-uses its session id and reconnects
   automatically within seconds.
4. **`sdptool` is mostly dead on BlueZ 5**: `add/del` don't work, and
   `browse <self-address>` fails with "No route to host" (the kernel
   rejects loopback connections). Verify SDP records via `btmon` traffic
   instead.
5. **D-Bus system-bus policy forbids calling another peer's custom
   interface as a normal user.** To unit-test your own `org.bluez.Profile1`
   object (fd-passing handshake), run the test as root. Also note:
   `Gio.DBusConnection.call_sync` in PyGObject has **no fd-list argument** —
   use `call_with_unix_fd_list_sync`, and build `h` (handle) values with
   `GLib.Variant.new_handle(idx)` (a plain int fails inside tuples).

## PipeWire / audio

6. **`module-pipe-source` is unreliable on PipeWire 1.4** for a producer
   that starts later than the module: after an underrun with an empty
   FIFO, the pipe-tunnel's reader fd silently disappears (verified via
   `/proc/<pid>/fd`), and writer-side `open()` blocks forever.
   Workaround in this project: feed a `module-null-sink` with `pacat`
   (real-time paced, officially maintained) and expose the sink's
   monitor through `module-virtual-source` as the microphone.
7. **Latency accounting**: PulseAudio's `module-pipe-source` keeps the
   FIFO open; PipeWire's implementation does not guarantee that — never
   assume PulseAudio semantics when porting pulse modules.

## Phone side (Android)

8. **The Android BT stack accumulates broken state** after repeated
   failed connect/bonding attempts (SDP cache, half-open sockets).
   After fixing the PC side, if the phone still can't connect, toggle
   phone Bluetooth off/on before blaming the stack again.
9. Radio-level ground truth lives in `btmon` on the PC, not in the
   phone's logcat (vendor stacks like this test device's log almost
   nothing over logcat).

### 2.4 GHz Wi-Fi shares the radio with Bluetooth Classic

A phone's Wi-Fi and Bluetooth share one 2.4 GHz front end. When the phone
is associated with a crowded 2.4 GHz network, RFCOMM throughput can
collapse from the ~96 KB/s needed by 48 kHz mono PCM to 20–40 KB/s:
frames arrive late and in bursts, capture→PC latency grows into seconds,
and the tail drains for roughly twice the speaking duration. The
receiver looks healthy (`RTT` stays in single-digit ms, its feed queue is
empty) because the phone's sender is being back-pressured. Confirm by
toggling phone Wi-Fi: off or on 5 GHz it returns to ~100 KB/s. Fix on
the phone side — use 5 GHz or turn Wi-Fi off while streaming.

## GTK / GNOME Wayland

10. **`set_keep_above()` and `present()` are no-ops for an already-mapped
    window on Wayland** — clients cannot force-raise themselves. The
    reliable trick: `hide()` then re-`show_all()` (idle callback); a
    freshly mapped window is always placed on top. Positioning windows
    at explicit coordinates is impossible on Wayland (compositor
    decides), so "restore window position" is not implementable.
11. **A stale `icon-theme.cache` in `~/.local/share/icons/hicolor/`**
    (e.g. created by running `gtk-update-icon-cache` in a dir without
    `index.theme`) blocks lookup of newly added icons. Delete the cache;
    or better, give AppIndicator an explicit
    `set_icon_theme_path(<your assets dir>)` so resolution never depends
    on theme scanning.
12. GNOME needs `gnome-shell-extension-appindicator` (Ubuntu ships it
    pre-enabled; vanilla GNOME does not) plus
    `gir1.2-ayatanaappindicator3-0.1` for Python bindings.

## App behavior notes (upstream protocol)

13. MicPick's UI requires **Connect before Start mic**; after a link
    loss the phone restarts the stream automatically (protocol §6.3) —
    a "silence after reconnect" usually means someone toggled the mic
    off in the app, not a broken pipeline.
14. Stopping the service must be distinguishable from quitting the app:
    "stop" = unregister profile + BYE to the phone (GUI stays), "quit" =
    full process exit. Keep them separate in any GUI you build.
