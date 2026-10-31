"""
LaluceNatz 75ch DMX Controller
================================
Controls two bars via:
  - Art-Net UDP broadcast (simulator + future network fixtures)
  - Enttec DMX USB Pro (real hardware, enabled via --hardware flag)

Bar 1: DMX address 001  Bar 2: DMX address 076
75ch mode layout:
  ch 1       master dimmer
  ch 2       strobe
  ch 3-14    warm beams (12 x 5W)
  ch 15-27   white strips (13 zones)
  ch 28-75   RGB pixels (16 x RGB = 48ch)

Usage:
  python dmx_controller.py                  # Art-Net only (simulator)
  python dmx_controller.py --hardware       # Art-Net + Enttec USB Pro
  python dmx_controller.py --list-ports     # show available serial ports
  python dmx_controller.py --diagnose       # walk through all 75 channels one by one

Dependencies:
  pip install mido python-rtmidi pyserial
"""

import argparse
import math
import random
import socket
import struct
import threading
import time
import sys

try:
    import mido
    MIDO_AVAILABLE = True
except ImportError:
    MIDO_AVAILABLE = False
    print("[warn] mido not installed — MIDI input disabled. pip install mido python-rtmidi")

try:
    import serial
    import serial.tools.list_ports
    SERIAL_AVAILABLE = True
except ImportError:
    SERIAL_AVAILABLE = False
    print("[warn] pyserial not installed — hardware output disabled. pip install pyserial")


# ─────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────

ARTNET_IP        = "127.0.0.1"   # localhost for simulator; change to "255.255.255.255" for LAN broadcast
ARTNET_PORT      = 6454
ARTNET_UNIVERSE  = 0

BAR1_ADDR        = 0             # DMX address 001 (0-indexed)
BAR2_ADDR        = 75            # DMX address 076 (0-indexed)
CHANNELS_PER_BAR = 75

W   = 12   # warm beam segments
WH  = 13   # white strip zones
RGB = 16   # RGB pixels

UPDATE_HZ = 44  # DMX refresh rate

MODE_GROUPS = {
    'ambient':  ['slow_warm', 'lava', 'harmonic', 'fire'],
    'rhythmic': ['chase', 'ripple', 'spring', 'particle', 'tempo_strobe', 'cv_duel'],
}
# Seasonal modes sit outside the auto-cycle groups and are appended last so
# existing C2 / CC20 mode indices stay put. Select with --mode or C2/CC20.
SEASONAL_MODES = ['halloween']
ALL_MODES = MODE_GROUPS['ambient'] + MODE_GROUPS['rhythmic'] + SEASONAL_MODES

# Tempo strobe subdivision mapping: beats-per-flash for each C5 step
# C5=4bars, C#5=2bars, D5=1bar, D#5=half, E5=beat, F5=dot8, F#5=8th,
# G5=dot16, G#5=16th, A5=triplet8, A#5=32nd, B5=64th
_STROBE_SUBDIVS = [16.0, 8.0, 4.0, 2.0, 1.0, 0.75, 0.5, 0.375, 0.25, 1/3, 0.125, 0.0625]


# ─────────────────────────────────────────────
# ART-NET
# ─────────────────────────────────────────────

class ArtNetSender:
    def __init__(self, ip=ARTNET_IP, port=ARTNET_PORT, universe=ARTNET_UNIVERSE):
        self.ip = ip
        self.port = port
        self.universe = universe
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self._seq = 0

    def send(self, dmx_data: list):
        """Send 512-channel Art-Net DMX packet."""
        data = list(dmx_data) + [0] * (512 - len(dmx_data))
        self._seq = (self._seq + 1) % 256
        header = (
            b'Art-Net\x00'          # ID
            + struct.pack('<H', 0x5000)  # OpOutput
            + b'\x00\x0e'           # ProtVer 14
            + bytes([self._seq])    # Sequence
            + b'\x00'               # Physical
            + struct.pack('<H', self.universe)
            + struct.pack('>H', 512)
        )
        self.sock.sendto(header + bytes(data), (self.ip, self.port))


# ─────────────────────────────────────────────
# ENTTEC DMX USB PRO
# ─────────────────────────────────────────────

class EnttecPro:
    """
    Enttec DMX USB Pro serial protocol.
    Wraps 512 DMX channels in the Enttec framing.
    """
    START_VAL  = 0x7E
    END_VAL    = 0xE7
    SEND_DMX   = 6

    def __init__(self, port: str, baudrate: int = 57600):
        self.port = serial.Serial(port, baudrate=baudrate, timeout=1)
        print(f"[enttec] connected on {port}")

    def send(self, dmx_data: list):
        data = list(dmx_data) + [0] * (512 - len(dmx_data))
        msg = (
            bytes([self.START_VAL, self.SEND_DMX])
            + struct.pack('<H', len(data) + 1)
            + b'\x00'
            + bytes(data)
            + bytes([self.END_VAL])
        )
        self.port.write(msg)

    def close(self):
        self.port.close()

    @staticmethod
    def list_ports():
        if not SERIAL_AVAILABLE:
            print("pyserial not installed")
            return []
        ports = list(serial.tools.list_ports.comports())
        print("\nAvailable serial ports:")
        for p in ports:
            print(f"  {p.device:30s} {p.description}")
        return ports


# ─────────────────────────────────────────────
# DMX UNIVERSE BUILDER
# ─────────────────────────────────────────────

class Universe:
    def __init__(self):
        self.channels = [0] * 512

    def set(self, addr_0indexed: int, value: int):
        """Set a single channel (0-indexed address)."""
        if 0 <= addr_0indexed < 512:
            self.channels[addr_0indexed] = max(0, min(255, int(value)))

    def write_bar(self, bar_addr: int, master: int, strobe: int,
                  warm: list, white: list, rgb_pixels: list):
        """
        Write all 75 channels for one bar.
          bar_addr   : 0-indexed start address (0 or 75)
          master     : 0-255
          strobe     : 0-255 (0-10 = off, 11-255 = strobe speed)
          warm       : list of 12 values 0-255
          white      : list of 13 values 0-255
          rgb_pixels : list of 16 (r,g,b) tuples
        """
        a = bar_addr
        self.set(a,   master)
        self.set(a+1, strobe)
        for i, v in enumerate(warm[:W]):
            self.set(a + 2 + i, v)          # ch 3-14  (offset 2-13)
        for i, v in enumerate(white[:WH]):
            self.set(a + 14 + i, v)         # ch 15-27 (offset 14-26)
        for i, (r, g, b) in enumerate(rgb_pixels[:RGB]):
            base = a + 27 + i * 3           # ch 28-75 (offset 27-74)
            self.set(base,     r)
            self.set(base + 1, g)
            self.set(base + 2, b)

    def as_list(self):
        return self.channels[:]


# ─────────────────────────────────────────────
# PHYSICS / EFFECT ENGINE
# ─────────────────────────────────────────────

def clamp(v, lo=0, hi=255):
    return max(lo, min(hi, v))

def hsl_to_rgb(h, s, l):
    """h: 0-360, s: 0-100, l: 0-100 → (r,g,b) 0-255"""
    s /= 100; l /= 100
    k = lambda n: (n + h / 30) % 12
    a = s * min(l, 1 - l)
    f = lambda n: l - a * max(-1, min(k(n) - 3, min(9 - k(n), 1)))
    return (round(f(0)*255), round(f(8)*255), round(f(4)*255))

def warm_color(v):
    """Convert a 0-255 intensity to warm white RGB."""
    return (clamp(v), clamp(int(v * 0.68)), clamp(int(v * 0.14)))

def apply_tint(r, g, b, hue, tint_amt, dim=1.0):
    tr, tg, tb = hsl_to_rgb(hue, 75, 50)
    t = tint_amt
    return (
        clamp(round((r + (tr - r) * t) * dim)),
        clamp(round((g + (tg - g) * t) * dim)),
        clamp(round((b + (tb - b) * t) * dim)),
    )


class PhysicsState:
    """Holds all per-mode physics state for both bars."""
    def __init__(self):
        self.reset()

    def reset(self):
        # ripple
        self.rip_h  = [([0.0]*RGB) for _ in range(2)]
        self.rip_v  = [([0.0]*RGB) for _ in range(2)]
        self.rip_w  = [([0.0]*W)   for _ in range(2)]
        # spring
        self.spr_d  = [([0.0]*RGB) for _ in range(2)]
        self.spr_v  = [([0.0]*RGB) for _ in range(2)]
        self.spr_w  = [([0.0]*W)   for _ in range(2)]
        # lava
        self.lava_h = [([0.0]*W)   for _ in range(2)]
        self.lava_r = [([0.0]*RGB) for _ in range(2)]
        # particles
        self.parts  = [[], []]
        # harmonic
        self.harm_amp   = [([0.0]*8) for _ in range(2)]
        self.harm_phase = [[i*0.7 for i in range(8)],
                           [i*0.7+0.4 for i in range(8)]]
        # slow warm
        self.slow_t = 0.0
        # fire
        self.fire_w = [([0.0]*W)   for _ in range(2)]
        self.fire_r = [([0.0]*RGB) for _ in range(2)]
        # halloween (ghosts + lightning are shared so they cross/flash both bars)
        self.hw_t       = 0.0
        self.hw_lantern = [([0.0]*W) for _ in range(2)]
        self.hw_ghosts  = []
        self.hw_bolt    = -1.0     # seconds since last lightning strike (<0 = none)
        self.hw_next    = 6.0      # seconds until next random strike


class EffectEngine:
    """
    Computes warm/white/rgb values for both bars on each tick.
    Call trigger_note(note, velocity) from MIDI thread.
    """

    def __init__(self):
        self.mode       = "slow_warm"
        self.master     = 210
        self.strobe     = 0
        self.bpm        = 120
        self.hue        = 220      # blue tint hue (180-280)
        self.tint_amt   = 0.35
        self.warm_mix   = 0.80
        self.white_glow = 0.25
        self.decay      = 0.94
        self.spread     = 4
        self.gravity    = 0.08
        self.floor_pct  = 0.30
        self.wave_width = 5
        self.speed        = 0.40
        self.cv_brightness = 1.0   # CC3 multiplier: 0.0=dark, 1.0=unity, 2.0=clip-white
        self.cv2           = 0.0   # CC2 normalized 0-1 (cursor A position in cv_duel)
        self.cv3           = 0.5   # CC3 normalized 0-1 (cursor B position in cv_duel)

        self.state      = PhysicsState()
        self._lock      = threading.Lock()
        self._beat      = 0
        self._beat_frac = 0.0
        self._beat_pos  = 0
        self._last_beat = time.time()
        self._scene_idx = 0
        self._scenes    = [(0,90,55),(200,85,50),(280,80,50),(30,90,55),(150,80,45)]

        # auto-cycle (beat-synced)
        self.auto_cycle     = True   # cycle through current group automatically
        self.cycle_beats    = 16.0   # beats between auto mode changes (default 4 bars)
        self._cycle_acc     = 0.0    # accumulated beats toward next change
        self.midi_locked    = False  # True when CC 20 explicitly picked a mode
        self.current_group  = 'ambient'

        # start beat clock thread
        self._running = True
        threading.Thread(target=self._beat_clock, daemon=True).start()

    def _beat_clock(self):
        while self._running:
            beat_s = 60.0 / self.bpm
            now = time.time()
            elapsed = now - self._last_beat
            self._beat_frac = (elapsed % beat_s) / beat_s
            new_beat = int(elapsed / beat_s)
            if new_beat > self._beat:
                beats_advanced = new_beat - self._beat
                self._beat = new_beat
                self._beat_pos = (self._beat_pos + 1) % RGB
                if self._beat % 4 == 0 and self.mode == 'scene':
                    self._scene_idx = (self._scene_idx + 1) % len(self._scenes)

                # auto-cycle through current group (beat-synced)
                if self.auto_cycle and not self.midi_locked:
                    self._cycle_acc += beats_advanced
                    if self._cycle_acc >= self.cycle_beats:
                        self._cycle_acc = 0.0
                        group_modes = MODE_GROUPS[self.current_group]
                        cur_idx = group_modes.index(self.mode) if self.mode in group_modes else -1
                        self.mode = group_modes[(cur_idx + 1) % len(group_modes)]
                        print(f"[auto] mode → {self.mode}")

            time.sleep(0.005)

    def trigger_note(self, note: int, velocity: int):
        """Call from MIDI thread. note 0-127, velocity 0-127."""
        pos = (note % 24) / 23.0            # map to 0-1 across bar
        rgb_pos = round(pos * (RGB - 1))
        w_pos   = round(pos * (W - 1))
        energy  = velocity / 127.0

        with self._lock:
            s = self.state
            if self.mode == 'ripple':
                for b in range(2):
                    s.rip_h[b][rgb_pos] += energy * 1.8
                    s.rip_w[b][w_pos]   += energy * 220
            elif self.mode == 'spring':
                for b in range(2):
                    s.spr_d[b][rgb_pos] += energy * 2.0
                    s.spr_w[b][w_pos]   += energy * 240
            elif self.mode == 'lava':
                for b in range(2):
                    s.lava_h[b][w_pos]   += energy * 0.9
                    s.lava_r[b][rgb_pos] += energy * 1.2
            elif self.mode == 'particle':
                for b in range(2):
                    count = max(1, round(energy * 4))
                    for _ in range(count):
                        s.parts[b].append({
                            'pos':  rgb_pos + (random.random()-0.5)*1.5,
                            'vel':  energy*(1.5+random.random()*2)*(1 if random.random()<0.5 else -1),
                            'vy':   -(1.0 + random.random()*energy*3),
                            'y':    0.0,
                            'energy': energy,
                            'hue':  200 + random.random()*80,
                            'age':  0.0,
                        })
                    if len(s.parts[b]) > 60:
                        s.parts[b] = s.parts[b][-60:]
            elif self.mode == 'harmonic':
                harm_idx = note % 8
                for b in range(2):
                    s.harm_amp[b][harm_idx] += energy * 1.5
            elif self.mode == 'chase':
                self._beat_pos = rgb_pos  # note overrides beat position
            elif self.mode == 'halloween':
                if velocity >= 100:
                    s.hw_bolt = 0.0          # hard hits call down lightning
                else:
                    self._spawn_ghost(pos * (RGB * 2 - 1), energy)

    def _spawn_ghost(self, gpos=None, energy=None):
        """Add a ghost to the shared 32-pixel strip spanning both bars."""
        s = self.state
        if gpos is None:
            gpos = random.choice([-2.0, RGB * 2 + 1.0])   # drift in from an edge
        direction = 1 if gpos < RGB else -1
        s.hw_ghosts.append({
            'pos':   gpos,
            'vel':   direction * (1.2 + random.random() * 2.0),
            'phase': random.random() * math.tau,
            'life':  0.0,
            'span':  5.0 + random.random() * 5.0,
            'peak':  energy if energy is not None else 0.6 + random.random() * 0.4,
        })
        if len(s.hw_ghosts) > 6:
            s.hw_ghosts = s.hw_ghosts[-6:]

    def tick(self, dt: float) -> tuple:
        """
        Advance physics by dt seconds.
        Returns (bar1_data, bar2_data) where each is
        (master, strobe, warm_list, white_list, rgb_list)
        """
        with self._lock:
            results = []
            for b in range(2):
                w, wh, rgb = self._compute_bar(b, dt)
                results.append((self.master, self.strobe, w, wh, rgb))
            return tuple(results)

    def _compute_bar(self, b: int, dt: float):
        s     = self.state
        dim   = (self.master / 255.0) * self.cv_brightness
        decay = self.decay ** (dt * 60)
        t     = time.time()
        bf    = self._beat_frac
        bp    = self._beat_pos
        bar_off = b * math.pi * 0.6

        warm  = [0] * W
        white = [0] * WH
        rgb   = [(0,0,0)] * RGB

        # ── SLOW WARM ──────────────────────────────────────────────────
        if self.mode == 'slow_warm':
            st = s.slow_t
            wc1 = ((math.sin(st*0.7+bar_off)+1)/2)*(W-1)
            wc2 = ((math.sin(st*0.4+bar_off+1.8)+1)/2)*(W-1)
            breathe = 0.75 + math.sin(st*1.1+bar_off*0.5)*0.25
            for i in range(W):
                d1 = abs(i-wc1); d2 = abs(i-wc2)
                w1 = max(0, 1-d1/self.wave_width)
                w2 = max(0, 1-d2/(self.wave_width*0.7))*0.6
                raw = self.floor_pct + (1-self.floor_pct)*min(1, w1+w2)
                warm[i] = clamp(round(raw*breathe*230*self.warm_mix))
            wb = 0.5+math.sin(st*0.9+bar_off+0.6)*0.5
            for i in range(WH):
                white[i] = clamp(round(wb*self.white_glow*180))
            for i in range(RGB):
                h = self.hue + math.sin(st*0.25+i*0.35+bar_off)*20
                lum = 20 + math.sin(st*0.5+i*0.45+bar_off)*15
                sat = 70 + math.sin(st*0.3+i*0.2)*15
                r,g,bv = hsl_to_rgb(max(0,h), max(40,sat), max(5,lum))
                rgb[i] = apply_tint(r,g,bv, self.hue, self.tint_amt, dim)
            if b == 0:
                s.slow_t += dt * self.speed * 0.4

        # ── BEAT CHASE ─────────────────────────────────────────────────
        elif self.mode == 'chase':
            for i in range(RGB):
                s.rip_h[b][i] *= 0.85
            if bp < RGB:
                s.rip_h[b][bp] = 1.0
            w_pos = round(bp * (W/RGB))
            for i in range(W):
                warm[i] = clamp(round(max(0,1-abs(i-w_pos)*1.2)*220*self.warm_mix))
            for i in range(WH):
                white[i] = clamp(round(30*self.white_glow))
            base_h = 30 if b == 0 else 50
            for i in range(RGB):
                v = s.rip_h[b][i]
                r,g,bv = hsl_to_rgb(base_h,90,50)
                rgb[i] = apply_tint(round(r*v),round(g*v),round(bv*v), self.hue, self.tint_amt*v, dim)

        # ── RIPPLE ─────────────────────────────────────────────────────
        elif self.mode == 'ripple':
            h_arr = s.rip_h[b]; v_arr = s.rip_v[b]
            tension = 120 * dt
            nh = h_arr[:]
            nv = v_arr[:]
            for i in range(RGB):
                left  = h_arr[i-1] if i>0     else h_arr[i]
                right = h_arr[i+1] if i<RGB-1 else h_arr[i]
                nv[i] = (v_arr[i] + tension*(left+right-2*h_arr[i])) * decay
                nh[i] = clamp(h_arr[i]+nv[i]*dt, -3, 3)
            s.rip_h[b] = nh; s.rip_v[b] = nv
            # warm wave spreading
            nw = s.rip_w[b][:]
            for i in range(W):
                l = s.rip_w[b][i-1] if i>0   else 0
                r = s.rip_w[b][i+1] if i<W-1 else 0
                nw[i] = clamp(s.rip_w[b][i]*decay + 0.08*(l+r-2*s.rip_w[b][i]), 0, 255)
            s.rip_w[b] = nw
            for i in range(RGB):
                v = abs(nh[i])
                r,g,bv = hsl_to_rgb(200, 80, clamp(v*55,0,80))
                rgb[i] = apply_tint(r,g,bv, self.hue, self.tint_amt, dim)
            for i in range(W):
                warm[i] = clamp(round(nw[i]*self.warm_mix))
            for i in range(WH):
                ri = min(RGB-1, round(i*RGB/WH))
                white[i] = clamp(round(abs(nh[ri])*30*self.white_glow))

        # ── SPRING BOUNCE ──────────────────────────────────────────────
        elif self.mode == 'spring':
            d = s.spr_d[b]; v = s.spr_v[b]
            k = 80*dt
            nd = d[:]; nv = v[:]
            for i in range(RGB):
                left   = d[i-1] if i>0     else 0
                right  = d[i+1] if i<RGB-1 else 0
                n_avg  = (left+right)/(1 if (i==0 or i==RGB-1) else 2)
                nv[i]  = (v[i] + k*(n_avg-d[i]) + (-30*dt*d[i])) * decay
                nd[i]  = clamp(d[i]+nv[i]*dt, -2, 2)
            s.spr_d[b]=nd; s.spr_v[b]=nv
            for i in range(W):
                s.spr_w[b][i] = max(s.spr_w[b][i]*decay,
                                    abs(nd[min(RGB-1,round(i*RGB/W))])*100)
            for i in range(RGB):
                v2 = clamp(nd[i],0,2)+clamp(-nd[i],0,2)
                r,g,bv = hsl_to_rgb(self.hue,80,clamp(v2*50,0,80))
                rgb[i] = apply_tint(r,g,bv, self.hue, self.tint_amt*0.6, dim)
            for i in range(W):
                warm[i] = clamp(round(s.spr_w[b][i]*self.warm_mix))
            for i in range(WH):
                ri = min(RGB-1, round(i*RGB/WH))
                white[i] = clamp(round(abs(nd[ri])*25*self.white_glow))

        # ── LAVA FLOW ──────────────────────────────────────────────────
        elif self.mode == 'lava':
            diff = 0.06*dt*60; cool = 0.994**(dt*60)
            def step_lava(arr):
                na = arr[:]
                for i in range(len(arr)):
                    l = arr[i-1] if i>0          else arr[i]
                    r = arr[i+1] if i<len(arr)-1 else arr[i]
                    na[i] = clamp(arr[i]*cool + diff*(l+r-2*arr[i]), 0, 1.5)
                return na
            s.lava_h[b] = step_lava(s.lava_h[b])
            s.lava_r[b] = step_lava(s.lava_r[b])
            for i in range(W):
                warm[i] = clamp(round(s.lava_h[b][i]*200*self.warm_mix))
            for i in range(RGB):
                v = s.lava_r[b][i]
                h = clamp(self.hue - v*30, 160, 280)
                lum = clamp(v*60, 0, 80)
                r,g,bv = hsl_to_rgb(h,80,lum)
                rgb[i] = apply_tint(r,g,bv, self.hue, self.tint_amt, dim)
            for i in range(WH):
                wi = min(W-1, round(i*W/WH))
                white[i] = clamp(round(s.lava_h[b][wi]*40*self.white_glow))

        # ── PARTICLE GRAVITY ───────────────────────────────────────────
        elif self.mode == 'particle':
            grav = self.gravity * 8
            alive = []
            for p in s.parts[b]:
                p['pos'] += p['vel']*dt*3
                p['vy']  += grav*dt
                p['y']   += p['vy']*dt
                p['age'] += dt
                p['energy'] *= 0.97**(dt*60)
                if p['y'] > 0:
                    p['y'] = 0; p['vy'] *= -0.55; p['vel'] *= 0.7
                if p['pos'] < 0:    p['pos']=0;    p['vel'] *= -0.6
                if p['pos'] > RGB-1:p['pos']=RGB-1;p['vel'] *= -0.6
                if p['energy'] > 0.02 and p['age'] < 8:
                    alive.append(p)
            s.parts[b] = alive
            w_arr = [0.0]*W
            for p in alive:
                if abs(p['y']) < 0.1:
                    wi = clamp(round(p['pos']*(W/RGB)), 0, W-1)
                    w_arr[wi] = min(230, w_arr[wi]+p['energy']*180)
            for i in range(W):
                w_arr[i] *= 0.93**(dt*60)
                warm[i] = clamp(round(w_arr[i]*self.warm_mix))
            for i in range(RGB):
                energy=0; hsum=0
                for p in alive:
                    d = abs(i-p['pos'])
                    c = max(0,1-d/self.spread)*p['energy']
                    energy += c; hsum += p['hue']*c
                if energy > 0.01:
                    h = hsum/energy
                    r,g,bv = hsl_to_rgb(h,85,clamp(energy*65,0,80))
                    rgb[i] = apply_tint(r,g,bv, self.hue, self.tint_amt, dim)
            for i in range(WH):
                wi = min(W-1,round(i*W/WH))
                white[i] = clamp(round(warm[wi]*0.15*self.white_glow))

        # ── HARMONIC ───────────────────────────────────────────────────
        elif self.mode == 'harmonic':
            for h in range(8):
                s.harm_amp[b][h] *= decay
            for i in range(RGB):
                tr=tg=tbv=0
                for h in range(8):
                    amp = s.harm_amp[b][h]
                    if amp < 0.005: continue
                    freq = h+1
                    wave = math.sin(math.pi*freq*i/(RGB-1)) * math.sin(t*(freq*0.8+0.3)+s.harm_phase[b][h])
                    v = amp*wave
                    hr,hg,hbv = hsl_to_rgb((self.hue+h*15)%360, 80, clamp(abs(v)*60,0,80))
                    tr+=hr*abs(v); tg+=hg*abs(v); tbv+=hbv*abs(v)
                mx = max(tr,tg,tbv,1); sc=min(1,255/mx)
                rgb[i] = apply_tint(round(tr*sc),round(tg*sc),round(tbv*sc), self.hue, self.tint_amt, dim)
            for i in range(W):
                total = sum(abs(math.sin(math.pi*(h+1)*i/(W-1))*s.harm_amp[b][h]) for h in range(8))
                warm[i] = clamp(round(total*120*self.warm_mix))
            for i in range(WH):
                ri = min(RGB-1,round(i*RGB/WH))
                white[i] = clamp(round((rgb[ri][2] if rgb[ri] else 0)*0.2*self.white_glow))

        # ── FIRE ───────────────────────────────────────────────────────
        elif self.mode == 'fire':
            for i in range(W):
                s.fire_w[b][i] = max(0, s.fire_w[b][i]*0.9+(random.random()*0.5 if random.random()<0.35 else 0))
            if random.random()<0.7: s.fire_w[b][0]=0.8+random.random()*0.2
            if random.random()<0.5: s.fire_w[b][1]=0.6+random.random()*0.3
            for i in range(W):
                warm[i] = clamp(round(s.fire_w[b][i]*230*self.warm_mix))
            for i in range(RGB):
                s.fire_r[b][i] = max(0, s.fire_r[b][i]*0.93+(random.random()*0.3 if random.random()<0.2 else 0))
                v = s.fire_r[b][i]*0.8
                rgb[i] = apply_tint(clamp(round(200*v)),round(40*v),0, self.hue, self.tint_amt*0.6, dim)
            for i in range(WH):
                wi = min(W-1,round(i*W/WH))
                white[i] = clamp(round(s.fire_w[b][wi]*30*self.white_glow))

        # ── HALLOWEEN ──────────────────────────────────────────────────
        elif self.mode == 'halloween':
            TOTAL = RGB * 2
            if b == 0:
                # shared state advances once per tick
                s.hw_t += dt * (0.3 + self.speed)
                s.hw_next -= dt
                if s.hw_next <= 0:
                    s.hw_bolt = 0.0
                    s.hw_next = 7.0 + random.random() * 12.0
                if s.hw_bolt >= 0:
                    s.hw_bolt += dt
                    if s.hw_bolt > 2.5:
                        s.hw_bolt = -1.0
                if random.random() < dt * 0.25:
                    self._spawn_ghost()
                alive = []
                for g in s.hw_ghosts:
                    g['life'] += dt
                    g['pos']  += g['vel'] * dt * (0.4 + self.speed)
                    if g['life'] < g['span'] and -4 < g['pos'] < TOTAL + 4:
                        alive.append(g)
                s.hw_ghosts = alive

            ht = s.hw_t
            # lightning: crack, short gap, double re-strike, then a beat of darkness
            bolt = 0.0
            hush = 1.0
            if s.hw_bolt >= 0:
                bt = s.hw_bolt
                for start, peak in ((0.0, 1.0), (0.11, 0.55), (0.24, 0.9)):
                    if bt >= start:
                        bolt = max(bolt, peak * math.exp(-(bt - start) * 22))
                if bt > 0.3:
                    hush = min(1.0, 0.15 + (bt - 0.3) * 0.5)

            # jack-o'-lanterns: two flickering pockets of candlelight per bar
            centers = (2.5, 8.5) if b == 0 else (3.0, 9.0)
            for i in range(W):
                tgt = 0.0
                for c in centers:
                    tgt = max(tgt, max(0.0, 1 - abs(i - c) / 2.2))
                flick = 0.55 + random.random() * 0.45
                if random.random() < 0.02:
                    flick *= 0.3                       # candle gutter
                cur = s.hw_lantern[b][i]
                s.hw_lantern[b][i] = cur + (tgt * flick - cur) * min(1, dt * 18)
                warm[i] = clamp(round((s.hw_lantern[b][i] * 190 * hush + bolt * 255) * self.warm_mix))

            # fog: slow purple ↔ toxic-green churn, ghosts + lightning on top
            for i in range(RGB):
                gi = b * RGB + i
                n = (math.sin(gi * 0.31 + ht * 0.9) + math.sin(gi * 0.17 - ht * 0.55 + 2.1)) * 0.5
                fog_h   = 275 if n > -0.1 else 105
                fog_lum = (6 + abs(n) * 18) * hush
                fr, fg, fb = hsl_to_rgb(fog_h, 85, fog_lum)
                ghost = 0.0
                for g in s.hw_ghosts:
                    life_env = math.sin(math.pi * min(1.0, g['life'] / g['span']))
                    wobble   = g['pos'] + math.sin(g['life'] * 2.3 + g['phase']) * 0.8
                    d = gi - wobble
                    ghost += math.exp(-d * d * 0.35) * life_env * g['peak']
                ghost = min(1.0, ghost)
                gr, gg, gb = hsl_to_rgb(175, 35, ghost * 72)
                br, bg, bb = hsl_to_rgb(225, 60, bolt * 92)
                r  = max(fr, gr, br); gch = max(fg, gg, bg); bv = max(fb, gb, bb)
                rgb[i] = apply_tint(r, gch, bv, self.hue, self.tint_amt * 0.2, dim)

            for i in range(WH):
                white[i] = clamp(round(bolt * 255 * max(self.white_glow, 0.6)))

        # ── TEMPO STROBE ──────────────────────────────────────────────
        elif self.mode == 'tempo_strobe':
            beat_s = 60.0 / self.bpm
            subdiv_s = self.speed * beat_s
            elapsed = t - self._last_beat
            if subdiv_s > 0:
                phase = (elapsed % subdiv_s) / subdiv_s
            else:
                phase = 0.0
            on = phase < 0.15
            if on:
                for i in range(W):
                    warm[i] = clamp(round(230 * self.warm_mix))
                for i in range(WH):
                    white[i] = clamp(round(180 * self.white_glow))
                r, g, bv = hsl_to_rgb(self.hue, 85, 75)
                for i in range(RGB):
                    rgb[i] = apply_tint(r, g, bv, self.hue, self.tint_amt, dim)

        # ── CV DUEL ────────────────────────────────────────────────────
        elif self.mode == 'cv_duel':
            # Cursors span both bars as one continuous 32-pixel strip.
            # cv2/cv3 0.0-1.0 maps to global pixel 0-31; each bar renders its slice.
            TOTAL = RGB * 2
            gpa = self.cv2 * (TOTAL - 1)   # global pixel position of cursor A
            gpb = self.cv3 * (TOTAL - 1)   # global pixel position of cursor B
            dist  = abs(gpa - gpb) / (TOTAL - 1)
            clash = max(0.0, 1.0 - dist * 5)
            hue_a = self.hue
            hue_b = (self.hue + 180) % 360
            for i in range(RGB):
                gi = b * RGB + i            # global pixel index for this bar's pixel i
                da = abs(gi - gpa)
                db = abs(gi - gpb)
                va = math.exp(-da * da * 0.12)
                vb = math.exp(-db * db * 0.12)
                ra, ga, bva = hsl_to_rgb(hue_a, 90, round(va * 70))
                rb, gb, bvb = hsl_to_rgb(hue_b, 90, round(vb * 70))
                boost = 1.0 + clash * 1.5
                r  = clamp(round((ra + rb) * boost * dim))
                g  = clamp(round((ga + gb) * boost * dim))
                bv = clamp(round((bva + bvb) * boost * dim))
                rgb[i] = (r, g, bv)
            # warm beams also span both bars, tracking cursor A
            TOTAL_W = W * 2
            gwa = self.cv2 * (TOTAL_W - 1)
            for i in range(W):
                gwi = b * W + i
                v = max(0.0, 1.0 - abs(gwi - gwa) / 3.0)
                warm[i] = clamp(round(v * 210 * self.warm_mix * (1 + clash)))
            # white strips pulse on collision
            glow = clash * (1.0 + math.sin(t * 60) * 0.3 * clash)
            for i in range(WH):
                white[i] = clamp(round(glow * 200 * self.white_glow))

        return (
            [clamp(v) for v in warm],
            [clamp(v) for v in white],
            [tuple(clamp(c) for c in px) for px in rgb],
        )

    def stop(self):
        self._running = False


# ─────────────────────────────────────────────
# MIDI CHANNEL 16 NOTE → PARAM CONTROL
# ─────────────────────────────────────────────

# Hue stops for C3 octave (48-59), one per semitone
_HUE_PRESETS = [0, 30, 60, 90, 120, 150, 180, 210, 240, 260, 280, 300]

def _handle_control_note(engine: EffectEngine, note: int):
    octave_start = (note // 12) * 12
    step = note % 12          # 0-11 within the octave

    # C2 (36-47) — mode select
    if octave_start == 36:
        if step < len(ALL_MODES):
            engine.mode = ALL_MODES[step]
            engine.midi_locked = True
            print(f"[ch16] mode → {engine.mode} (locked)")

    # C3 (48-59) — hue presets
    elif octave_start == 48:
        engine.hue = _HUE_PRESETS[step]
        print(f"[ch16] hue → {engine.hue}")

    # C4 (60-71) — brightness (12 steps, ~20 to 255)
    elif octave_start == 60:
        engine.master = clamp(round(20 + step / 11 * 235))
        print(f"[ch16] brightness → {engine.master}")

    # C5 (72-83) — speed / strobe subdivision / auto-cycle interval
    elif octave_start == 72:
        if engine.mode == 'tempo_strobe':
            engine.speed = _STROBE_SUBDIVS[step]
            print(f"[ch16] strobe subdiv → {engine.speed} beats/flash")
        else:
            engine.speed = round(0.05 + step / 11 * 1.95, 2)
            print(f"[ch16] speed → {engine.speed}")
        engine.cycle_beats = _STROBE_SUBDIVS[step]
        engine._cycle_acc = 0.0
        print(f"[ch16] auto-cycle interval → {engine.cycle_beats} beats")

    # C6 (84-95) — group / auto-cycle
    elif octave_start == 84:
        if step == 0:    # C  — ambient group, auto-cycle on
            engine.current_group = 'ambient'
            engine.midi_locked = False
            engine.mode = MODE_GROUPS['ambient'][0]
            engine._cycle_acc = 0.0
            print("[ch16] group → ambient, auto-cycle on")
        elif step == 1:  # C# — rhythmic group, auto-cycle on
            engine.current_group = 'rhythmic'
            engine.midi_locked = False
            engine.mode = MODE_GROUPS['rhythmic'][0]
            engine._cycle_acc = 0.0
            print("[ch16] group → rhythmic, auto-cycle on")
        elif step == 2:  # D  — lock current mode
            engine.midi_locked = True
            print(f"[ch16] locked on {engine.mode}")
        elif step == 3:  # D# — unlock, resume auto-cycle
            engine.midi_locked = False
            engine._cycle_acc = 0.0
            print(f"[ch16] auto-cycle resumed ({engine.current_group})")


# ─────────────────────────────────────────────
# MIDI INPUT
# ─────────────────────────────────────────────

def start_midi_listener(engine: EffectEngine, debug: bool = False):
    if not MIDO_AVAILABLE:
        print("[midi] mido not available, skipping MIDI input")
        return

    ports = mido.get_input_names()
    print("\nAvailable MIDI inputs:")
    for p in ports:
        print(f"  {p}")

    hermod_port = next((p for p in ports if 'hermod' in p.lower()), None)
    if not hermod_port and ports:
        hermod_port = ports[0]
        print(f"[midi] Hermod not found, using: {hermod_port}")
    elif hermod_port:
        print(f"[midi] Connected to: {hermod_port}")
    else:
        print("[midi] No MIDI ports found")
        return

    if debug:
        print("[midi] debug mode — printing all incoming messages")

    clock_count = 0
    last_clock  = time.time()

    def listen():
        nonlocal clock_count, last_clock
        with mido.open_input(hermod_port) as port:
            for msg in port:
                if debug and msg.type != 'clock':
                    print(f"[midi] {msg}")
                if msg.type == 'clock':
                    clock_count += 1
                    if clock_count % 24 == 0:
                        now = time.time()
                        bpm = 60.0 / (now - last_clock)
                        engine.bpm = clamp(round(bpm), 40, 240)
                        last_clock = now
                elif msg.type == 'note_on' and msg.velocity > 0:
                    if msg.channel == 15:   # MIDI channel 16 → param control only
                        _handle_control_note(engine, msg.note)
                    else:                   # all other channels → physics trigger
                        engine.trigger_note(msg.note, msg.velocity)
                elif msg.type == 'control_change':
                    if msg.control == 2 and msg.channel == 15:
                        v = msg.value / 127.0
                        engine.cv2 = v
                        engine.hue = round(v * 359)   # full-spectrum hue in other modes
                    elif msg.control == 3 and msg.channel == 15:
                        v = msg.value / 127.0
                        engine.cv3 = v
                        engine.cv_brightness = v / 0.5  # centered at 0.5=unity in other modes
                    elif msg.control == 20:
                        # explicit mode select — locks auto-cycle
                        idx = round(msg.value / 127 * (len(ALL_MODES) - 1))
                        engine.mode = ALL_MODES[idx]
                        engine.midi_locked = True
                        print(f"[midi] mode → {engine.mode} (locked)")
                    elif msg.control == 21:
                        engine.tint_amt = msg.value / 127.0
                    elif msg.control == 22:
                        engine.master = round(msg.value * 2)
                    elif msg.control == 23:
                        engine.hue = round(180 + (msg.value/127)*100)
                    elif msg.control == 24:
                        # group select — re-enables auto-cycle
                        engine.current_group = 'ambient' if msg.value < 64 else 'rhythmic'
                        engine.midi_locked = False
                        engine.mode = MODE_GROUPS[engine.current_group][0]
                        engine._cycle_acc = 0.0
                        print(f"[midi] group → {engine.current_group}, auto-cycle on")

    threading.Thread(target=listen, daemon=True).start()


# ─────────────────────────────────────────────
# DIAGNOSTIC MODE
# ─────────────────────────────────────────────

def run_diagnostic(artnet: ArtNetSender, enttec=None):
    print("\n─── DIAGNOSTIC MODE ───")
    print("Walks through all 75 channels on bar 1, one at a time.")
    print("Watch the fixture and note what lights up.\n")
    universe = Universe()
    for ch in range(1, 76):
        universe.channels = [0]*512
        universe.set(BAR1_ADDR,     200)  # master on
        universe.set(BAR1_ADDR+ch-1, 200)  # test channel
        artnet.send(universe.as_list())
        if enttec:
            enttec.send(universe.as_list())
        label = f"ch {ch:2d}"
        if ch == 1:   label += " (master dim)"
        elif ch == 2: label += " (strobe)"
        elif 3<=ch<=14: label += f" (warm beam {ch-2})"
        elif 15<=ch<=27: label += f" (white zone {ch-14})"
        elif 28<=ch<=75:
            px = (ch-28)//3 + 1
            col = ['R','G','B'][(ch-28)%3]
            label += f" (RGB pixel {px} — {col})"
        print(f"  {label}", end="  ")
        input("← enter to advance")
    print("\nDiagnostic complete.")


# ─────────────────────────────────────────────
# MAIN LOOP
# ─────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="LaluceNatz DMX controller")
    parser.add_argument('--hardware',    action='store_true', help='Enable Enttec DMX USB Pro output')
    parser.add_argument('--port',        default=None,        help='Serial port for Enttec (e.g. /dev/tty.usbserial-EN001)')
    parser.add_argument('--list-ports',  action='store_true', help='List available serial ports and exit')
    parser.add_argument('--diagnose',    action='store_true', help='Run channel diagnostic')
    parser.add_argument('--mode',           default=None,        help='Starting mode (disables auto-cycle)')
    parser.add_argument('--group',          default='ambient',   choices=['ambient','rhythmic'], help='Starting mode group for auto-cycle')
    parser.add_argument('--cycle-beats',    default=16,          type=float, help='Beats between auto mode changes (default 16 = 4 bars)')
    parser.add_argument('--no-auto-cycle',  action='store_true', help='Disable auto mode cycling')
    parser.add_argument('--debug-midi',     action='store_true', help='Print all incoming MIDI messages')
    parser.add_argument('--artnet-ip',      default='127.0.0.1', help='Art-Net destination IP')
    args = parser.parse_args()

    if args.list_ports:
        EnttecPro.list_ports()
        sys.exit(0)

    artnet = ArtNetSender(ip=args.artnet_ip)
    print(f"[artnet] sending to {args.artnet_ip}:{ARTNET_PORT}")

    enttec = None
    if args.hardware:
        if not SERIAL_AVAILABLE:
            print("[error] pyserial not installed"); sys.exit(1)
        port = args.port
        if not port:
            ports = list(serial.tools.list_ports.comports())
            enttec_ports = [p for p in ports if 'usbserial' in p.device.lower() or 'ftdi' in p.description.lower()]
            if enttec_ports:
                port = enttec_ports[0].device
                print(f"[enttec] auto-detected: {port}")
            else:
                print("[error] No Enttec found. Use --port /dev/tty.usbserial-XXXX")
                EnttecPro.list_ports()
                sys.exit(1)
        enttec = EnttecPro(port)

    if args.diagnose:
        run_diagnostic(artnet, enttec)
        sys.exit(0)

    engine = EffectEngine()
    engine.current_group  = args.group
    engine.cycle_beats    = args.cycle_beats
    engine.auto_cycle     = not args.no_auto_cycle

    if args.mode:
        engine.mode        = args.mode
        engine.midi_locked = True
    else:
        engine.mode = MODE_GROUPS[engine.current_group][0]

    cycle_status = f"auto-cycle every {engine.cycle_beats:.0f} beats" if engine.auto_cycle else "auto-cycle off"
    print(f"[engine] starting in mode: {engine.mode} ({engine.current_group} group, {cycle_status})")

    start_midi_listener(engine, debug=args.debug_midi)

    universe = Universe()
    interval = 1.0 / UPDATE_HZ
    last_tick = time.time()

    print(f"\n[running] {UPDATE_HZ}hz refresh — Ctrl+C to stop\n")

    try:
        while True:
            now = time.time()
            dt = now - last_tick
            last_tick = now

            bar1_data, bar2_data = engine.tick(dt)
            universe.write_bar(BAR1_ADDR, *bar1_data)
            universe.write_bar(BAR2_ADDR, *bar2_data)

            artnet.send(universe.as_list())
            if enttec:
                enttec.send(universe.as_list())

            elapsed = time.time() - now
            sleep_t = max(0, interval - elapsed)
            time.sleep(sleep_t)

    except KeyboardInterrupt:
        print("\n[stop] shutting down")
        engine.stop()
        # blackout
        universe.channels = [0]*512
        artnet.send(universe.as_list())
        if enttec:
            enttec.send(universe.as_list())
            enttec.close()


if __name__ == '__main__':
    main()
