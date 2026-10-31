# DMX Light Controller

A Python DMX controller with a physics-driven animation engine, MIDI/CV input, Art-Net output, and a browser-based simulator. Built around two RGBW pixel bars but easy to adapt to other fixtures.

---

## Files

| File | Purpose |
|------|---------|
| `dmx_controller.py` | Animation engine, MIDI input, Art-Net + Enttec output |
| `dmx_simulator.html` | Fullscreen browser visualizer |
| `dmx_proxy.py` | Bridges Art-Net UDP → WebSocket for the browser |

---

## Setup

```bash
uv venv && uv pip install mido python-rtmidi pyserial websockets
source .venv/bin/activate
```

---

## Run (simulator only)

Three terminals:

```bash
python3 dmx_controller.py    # engine
python3 dmx_proxy.py         # UDP → WebSocket
open dmx_simulator.html      # press F for fullscreen
```

## Run with hardware (Enttec USB DMX Pro)

```bash
python3 dmx_controller.py --list-ports
python3 dmx_controller.py --hardware              # auto-detect
python3 dmx_controller.py --hardware --port <serial-port>
```

The simulator and hardware receive the same Art-Net stream in parallel.

---

## Modes

Modes are grouped into **ambient** (calm, generative) and **rhythmic** (beat/note-reactive). The controller auto-cycles within the active group; CC messages can lock a mode or switch groups.

- **Ambient:** `slow_warm`, `lava`, `harmonic`, `fire`
- **Rhythmic:** `chase`, `ripple`, `spring`, `particle`, `tempo_strobe`, `cv_duel`
- **Seasonal:** `halloween` — not in an auto-cycle group; pick it with `--mode halloween`, C2 note A#2 (46), or the top of CC 20

### `halloween`

Jack-o'-lantern candle flicker on the warm beams, purple/toxic-green fog churning across the RGB pixels, and pale ghosts that drift across both bars as one 32-pixel strip. Lightning strikes at random every 7–19 s: a crack, a double re-strike on every white zone, then a moment of near-darkness before the fog comes back. Notes with velocity ≥ 100 call down lightning; softer notes spawn a ghost at the note's position. Speed (C5) sets how fast the fog and ghosts move.

```bash
python3 dmx_controller.py --mode fire             # lock a mode
python3 dmx_controller.py --group rhythmic        # start in a group
python3 dmx_controller.py --cycle-beats 32        # cycle every 32 beats
python3 dmx_controller.py --no-auto-cycle
```

---

## MIDI control

### Note triggers (channels 1–15)

Note-on messages fire physics events. Pitch maps left→right across the rig.

### Channel 16 — parameter control (note blocks)

| Notes | Function |
| ----- | -------- |
| C2 (36–47) | Mode select |
| C3 (48–59) | Hue presets (red → magenta in 12 stops) |
| C4 (60–71) | Brightness (12 steps) |
| C5 (72–83) | Speed / strobe subdivision |
| C6 (84–95) | Group select, lock/unlock auto-cycle |

### CC mapping

| CC | Function |
|----|----------|
| 20 | Mode select (0–127 → mode index, locks auto-cycle) |
| 21 | Tint amount |
| 22 | Master brightness |
| 23 | Hue |
| 24 | Group select (0–63 ambient, 64–127 rhythmic, re-enables auto-cycle) |

CC2 / CC3 also drive CV-style cursors used by `cv_duel` and as a global brightness multiplier.

---

## Adapting to other fixtures

The engine is layer-based and assumes a per-pixel RGB strip plus optional warm beams and white zones. To adapt:

1. **Channel layout** — edit the constants at the top of `dmx_controller.py` (`WARM`, `WHITE`, `RGB`, per-bar offsets) to match your fixture's DMX profile.
2. **Diagnose unknown fixtures** — `python3 dmx_controller.py --diagnose` walks every channel one at a time so you can map what each one actually does.
3. **Output transport** — Art-Net works with most modern DMX nodes. For USB, the Enttec USB DMX Pro path is built in; swap in any `pyserial`-compatible device by editing the output writer.
4. **More fixtures** — duplicate the per-bar render block and bump the DMX start address.

---

## Art-Net over LAN

Set `--artnet-ip 255.255.255.255` (or any node's IP) to send Art-Net to a wired or wireless DMX node on the network instead of (or alongside) the local simulator.
