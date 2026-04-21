# LaluceNatz DMX Controller
## Two 75ch bars · Enttec USB Pro · MIDI from Hermod · Fullscreen simulator

---

## Files

| File | Purpose |
|------|---------|
| `dmx_controller.py` | Main controller — physics engine, MIDI input, Art-Net + Enttec output |
| `dmx_simulator.html` | Fullscreen browser visualizer — open this in Chrome/Firefox |
| `dmx_proxy.py` | Bridges Art-Net UDP → WebSocket so the browser can receive packets |

---

## Setup

```bash
uv venv && uv pip install mido python-rtmidi pyserial websockets
source .venv/bin/activate
```

---

## Running (simulator only — no hardware yet)

Open three terminals (activate the venv in each):

**Terminal 1 — controller:**
```bash
source .venv/bin/activate
python3 dmx_controller.py
```

**Terminal 2 — proxy:**
```bash
source .venv/bin/activate
python3 dmx_proxy.py
```

**Terminal 3 — open simulator:**
```bash
open dmx_simulator.html      # macOS
# or just double-click the file in Finder
# Press F for fullscreen
```

---

## Running with real Enttec hardware

First, find your Enttec port:
```bash
python3 dmx_controller.py --list-ports
```

Then run with hardware enabled:
```bash
python3 dmx_controller.py --hardware
# auto-detects the Enttec port

# or specify manually:
python3 dmx_controller.py --hardware --port /dev/tty.usbserial-EN001
```

The simulator still works in parallel — same Art-Net stream goes to both.

---

## Fixture setup

Set both bars to **75ch DMX mode** using the onboard menu:
- Bar 1: DMX address **001**
- Bar 2: DMX address **076**

Daisy-chain: Computer → Enttec → DMX cable → Bar 1 DMX IN → DMX cable → Bar 2 DMX IN → Terminator cap

---

## Channel map (75ch mode)

| Channels | Layer | Count |
|----------|-------|-------|
| 1 | Master dimmer | 1 |
| 2 | Strobe speed | 1 |
| 3–14 | Warm beam LEDs (12 × 5W) | 12 |
| 15–27 | White strip zones | 13 |
| 28–75 | RGB pixels — 16 × (R,G,B) | 48 |

Bar 2 starts at address 076, same layout.

---

## Modes

Modes are grouped into **ambient** (calm, generative) and **rhythmic** (beat/note-reactive).
By default the controller auto-cycles through the active group every 60 seconds.
Sending CC 20 locks a specific mode; CC 24 picks a group and re-enables auto-cycle.

### Ambient group

| Mode | Description |
|------|-------------|
| `slow_warm` | Slow drifting warm beams, blue RGB undercurrent |
| `lava` | Heat pools, oozes sideways |
| `harmonic` | Standing wave harmonics per pitch |
| `fire` | Flickering fire simulation |

### Rhythmic group

| Mode | Description |
|------|-------------|
| `chase` | Beat-synced pulse travels L→R |
| `ripple` | Wave physics, note hits create ripples |
| `spring` | Plucked string simulation per note |
| `particle` | Note launches arcing particles |

---

## MIDI mapping (from Hermod)

### Channel 1-15 — physics triggers

Note on messages trigger physics events — pitch maps L→R across bars.

### Channel 16 — parameter control (note blocks)

| Octave | Notes | Controls | Detail |
|--------|-------|----------|--------|
| C2 | 36–47 | Mode select | C=slow_warm D=lava E=harmonic F=fire G=chase A=ripple B=spring C#=particle |
| C3 | 48–59 | Hue presets | 12 stops: red → orange → yellow → green → cyan → blue → indigo → magenta |
| C4 | 60–71 | Brightness | 12 steps dim→full |
| C5 | 72–83 | Speed | 12 steps slow→fast |
| C6 | 84–95 | Group / auto-cycle | C=ambient C#=rhythmic D=lock D#=unlock |

### CC mapping

| CC | Controls |
|----|---------|
| 20 | Mode select — picks one of 8 modes (0-127), **locks** auto-cycle |
| 21 | Tint amount (0 = no tint, 127 = full blue) |
| 22 | Master brightness |
| 23 | Blue hue (180=cyan → 280=indigo) |
| 24 | Group select — 0-63 = ambient, 64-127 = rhythmic; **re-enables** auto-cycle |

---

## Auto-cycle options

```bash
# start in rhythmic group, cycle every 30 seconds
python3 dmx_controller.py --group rhythmic --cycle-interval 30

# start on a specific mode (disables auto-cycle)
python3 dmx_controller.py --mode fire

# disable auto-cycle entirely
python3 dmx_controller.py --no-auto-cycle
```

---

## Diagnosing your fixture

When your bars arrive, run the channel walker to map what each channel actually does:
```bash
python3 dmx_controller.py --diagnose
```
Steps through all 75 channels one by one. Press Enter to advance.
Watch the bar and note down R/G/B order for ch 28-75.

---

## LAN broadcast (future — wireless DMX)

Change `ARTNET_IP` in `dmx_controller.py` to `255.255.255.255` to broadcast
Art-Net to the whole network. Any Art-Net node on the LAN will receive it.
