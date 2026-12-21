"""
fip_xplane.py - Free bridge: X-Plane (any OS, over the network) -> Saitek/Logitech FIP on Windows.

- Reads instrument values from X-Plane with its built-in UDP "RREF" interface (port 49000).
  Nothing has to be installed in X-Plane.
- Draws the classic six-pack (ASI, attitude, altimeter, turn coordinator, heading, VSI).
- Sends the picture to every connected Flight Instrument Panel through Logitech's
  DirectOutput.dll (installed with the FIP driver).
- Soft keys S1-S6 on each FIP pick the instrument; the lit key shows which one is active.

Usage (Windows):  py fip_xplane.py --xplane 192.168.1.60
Preview gauges without a FIP:  py fip_xplane.py --preview
"""

import argparse
import math
import os
import socket
import struct
import sys
import threading
import time
import uuid

from PIL import Image, ImageDraw, ImageFont

W, H = 320, 240          # FIP screen size
CX, CY, R = 160, 120, 112  # dial centre and radius

# ---------------------------------------------------------------- X-Plane data

DATAREFS = {
    "ias":      "sim/cockpit2/gauges/indicators/airspeed_kts_pilot",
    "pitch":    "sim/flightmodel/position/theta",
    "roll":     "sim/flightmodel/position/phi",
    "alt":      "sim/cockpit2/gauges/indicators/altitude_ft_pilot",
    "baro":     "sim/cockpit2/gauges/actuators/barometer_setting_in_hg_pilot",
    "turn":     "sim/cockpit2/gauges/indicators/turn_rate_heading_deg_pilot",
    "slip":     "sim/cockpit2/gauges/indicators/slip_deg",
    "hdg":      "sim/cockpit2/gauges/indicators/heading_electric_deg_mag_pilot",
    "hdg_bug":  "sim/cockpit2/autopilot/heading_dial_deg_mag_pilot",
    "vsi":      "sim/cockpit2/gauges/indicators/vvi_fpm_pilot",
}
KEYS = list(DATAREFS)


# X-Plane "Data Output" rows (Settings -> Data Output, "Network via UDP" column).
# row number -> list of (value position in the row, our key)
DATA_ROWS = {
    3:  [(0, "ias")],                          # Speeds: Vind kias
    4:  [(2, "vsi")],                          # Mach, VVI, g-load: VVI fpm
    17: [(0, "pitch"), (1, "roll"), (3, "hdg")],  # Pitch, roll & headings (mag)
    18: [(1, "slip")],                         # AoA, side-slip & paths: beta
    20: [(2, "alt")],                          # Lat, lon & altitude: alt ft MSL
}


class XPlaneLink:
    """Gets values from X-Plane two ways, whichever works:
    1. RREF: we ask X-Plane (port 49000) and it answers us.
    2. DATA: X-Plane's "Data Output" pushes rows to this PC's IP and port.
    """

    def __init__(self, host, port=49000, freq=60, listen_ports=(), verbose=False):
        self.addr = (host, port)
        self.freq = freq
        self.verbose = verbose
        self.values = {k: 0.0 for k in KEYS}
        self.values["baro"] = 29.92
        self.last_rx = 0.0
        self.last_rref = 0.0
        self.counts = {"RREF": 0, "DATA": 0, "other": 0}
        self.senders = set()
        self._prev_hdg = None
        self.lock = threading.Lock()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        self.sock.settimeout(0.5)
        self.listen_socks = []
        for lp in listen_ports:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.bind(("0.0.0.0", lp))
            except OSError as e:
                print(f"Can't listen on UDP {lp} ({e}) - skipping", flush=True)
                continue
            s.settimeout(0.5)
            self.listen_socks.append((lp, s))
        self.running = True

    def _subscribe(self, freq):
        for i, k in enumerate(KEYS):
            ref = DATAREFS[k].encode() + b"\x00"
            msg = b"RREF\x00" + struct.pack("<ii400s", freq, i, ref)
            try:
                self.sock.sendto(msg, self.addr)
            except OSError as e:
                if self.verbose:
                    print("RREF send failed:", e, flush=True)

    def start(self):
        threading.Thread(target=self._rx_loop, args=(self.sock, 0), daemon=True).start()
        for lp, s in self.listen_socks:
            threading.Thread(target=self._rx_loop, args=(s, lp), daemon=True).start()
        threading.Thread(target=self._sub_loop, daemon=True).start()
        if self.listen_socks:
            ports = ", ".join(str(lp) for lp, _ in self.listen_socks)
            print(f"Also listening for X-Plane Data Output on UDP {ports}", flush=True)

    def _sub_loop(self):
        # Re-subscribe regularly so a restarted X-Plane picks us up again.
        while self.running:
            self._subscribe(self.freq)
            time.sleep(5)

    def _rx_loop(self, sock, lport):
        while self.running:
            try:
                data, src = sock.recvfrom(8192)
            except (socket.timeout, OSError):
                continue
            with self.lock:
                if src[0] not in self.senders:
                    self.senders.add(src[0])
                    print(f"Packets arriving from {src[0]} (port {lport or 'reply'})", flush=True)
            if data.startswith(b"RREF"):
                self._handle_rref(data[5:])
            elif data.startswith(b"DATA"):
                self._handle_data(data[5:])
            else:
                with self.lock:
                    self.counts["other"] += 1

    def _handle_rref(self, payload):
        with self.lock:
            for off in range(0, len(payload) - 7, 8):
                idx, val = struct.unpack_from("<if", payload, off)
                if 0 <= idx < len(KEYS) and math.isfinite(val):
                    self.values[KEYS[idx]] = val
            now = time.time()
            self.last_rx = self.last_rref = now
            self.counts["RREF"] += 1

    def _handle_data(self, payload):
        now = time.time()
        got = {}
        for off in range(0, len(payload) - 35, 36):
            row = struct.unpack_from("<i8f", payload, off)
            for pos, key in DATA_ROWS.get(row[0], []):
                val = row[1 + pos]
                if math.isfinite(val) and val > -998:   # -999 = unused slot
                    got[key] = val
        with self.lock:
            self.counts["DATA"] += 1
            if now - self.last_rref < 2:
                return            # RREF is working and is more accurate; ignore DATA
            if "hdg" in got:
                # X-Plane's data output has no turn-rate row, so work it out from heading
                if self._prev_hdg is not None:
                    dt = now - self._prev_hdg[1]
                    if dt > 0.01:
                        dh = (got["hdg"] - self._prev_hdg[0] + 540) % 360 - 180
                        rate = dh / dt
                        self.values["turn"] = 0.8 * self.values["turn"] + 0.2 * rate
                self._prev_hdg = (got["hdg"], now)
            self.values.update(got)
            if got:
                self.last_rx = now

    def snapshot(self):
        with self.lock:
            v = dict(self.values)
            v["_age"] = time.time() - self.last_rx if self.last_rx else 1e9
            v["_counts"] = dict(self.counts)
        return v

    def stop(self):
        self.running = False
        self._subscribe(0)  # unsubscribe


# ---------------------------------------------------------------- drawing

def _font(size):
    for name in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


F_SMALL, F_MED, F_BIG = _font(14), _font(18), _font(24)
WHITE, BLACK = (255, 255, 255), (0, 0, 0)
SKY, GROUND = (40, 110, 200), (130, 80, 30)
GREEN, YELLOW, RED, ORANGE = (0, 190, 0), (240, 200, 0), (220, 0, 0), (255, 140, 0)


def polar(r, deg, cx=CX, cy=CY):
    """Point at radius r, angle deg measured clockwise from 12 o'clock."""
    a = math.radians(deg)
    return cx + r * math.sin(a), cy - r * math.cos(a)


def text_c(d, xy, s, font, fill=WHITE):
    d.text(xy, s, font=font, fill=fill, anchor="mm")


def bezel(d):
    d.ellipse((CX - R - 4, CY - R - 4, CX + R + 4, CY + R + 4), outline=(90, 90, 90), width=4)


def needle(d, deg, length, width=5, fill=WHITE, tail=14):
    tip = polar(length, deg)
    back = polar(-tail, deg)
    d.line([back, tip], fill=fill, width=width)
    d.ellipse((CX - 7, CY - 7, CX + 7, CY + 7), fill=(60, 60, 60), outline=fill)


def ticks(d, start, end, step, r_out, r_in, width=2, fill=WHITE, val_to_deg=None):
    v = start
    while v <= end + 1e-6:
        a = val_to_deg(v)
        d.line([polar(r_in, a), polar(r_out, a)], fill=fill, width=width)
        v += step


def arc(d, r, a0, a1, fill, width):
    # PIL arcs: 0 deg = 3 o'clock, clockwise. Convert from 12 o'clock.
    d.arc((CX - r, CY - r, CX + r, CY + r), a0 - 90, a1 - 90, fill=fill, width=width)


def no_data(img, host):
    d = ImageDraw.Draw(img)
    d.rectangle((10, 95, 310, 145), fill=(120, 0, 0))
    text_c(d, (160, 110), "NO DATA FROM X-PLANE", F_MED)
    text_c(d, (160, 132), host, F_SMALL)


# --- airspeed (Cessna 172-ish markings)
def asi_deg(kt):
    return max(0, min(kt, 200)) / 200 * 330


def draw_asi(v):
    img = Image.new("RGB", (W, H), BLACK)
    d = ImageDraw.Draw(img)
    bezel(d)
    arc(d, R - 6, asi_deg(40), asi_deg(85), WHITE, 6)
    arc(d, R - 12, asi_deg(48), asi_deg(129), GREEN, 8)
    arc(d, R - 12, asi_deg(129), asi_deg(163), YELLOW, 8)
    d.line([polar(R - 20, asi_deg(163)), polar(R, asi_deg(163))], fill=RED, width=4)
    ticks(d, 0, 200, 5, R - 2, R - 10, 1, val_to_deg=asi_deg)
    ticks(d, 0, 200, 10, R - 2, R - 18, 2, val_to_deg=asi_deg)
    for kt in range(40, 201, 20):
        text_c(d, polar(R - 36, asi_deg(kt)), str(kt), F_SMALL)
    text_c(d, (CX, CY - 52), f"{v['ias']:.0f}", F_MED, YELLOW)
    text_c(d, (CX, CY - 28), "AIRSPEED", F_SMALL)
    text_c(d, (CX, CY + 28), "KNOTS", F_SMALL)
    needle(d, asi_deg(v["ias"]), R - 16)
    return img


# --- attitude
def draw_attitude(v):
    px = 4.0  # pixels per degree of pitch
    S, C = 420, 210  # canvas just bigger than the screen's diagonal, so rotation leaves no gaps
    big = Image.new("RGB", (S, S), SKY)
    bd = ImageDraw.Draw(big)
    hy = C + v["pitch"] * px
    bd.rectangle((0, hy, S, S), fill=GROUND)
    bd.line((0, hy, S, hy), fill=WHITE, width=3)
    for p in range(-30, 31, 5):
        if p == 0:
            continue
        y = hy - p * px
        half = 40 if p % 10 == 0 else 20
        bd.line((C - half, y, C + half, y), fill=WHITE, width=2)
        if p % 10 == 0:
            bd.text((C + half + 14, y), str(abs(p)), font=F_SMALL, fill=WHITE, anchor="mm")
            bd.text((C - half - 14, y), str(abs(p)), font=F_SMALL, fill=WHITE, anchor="mm")
    # roll pointer on the moving card
    bd.polygon([(C, C - R + 22), (C - 8, C - R + 36), (C + 8, C - R + 36)], fill=ORANGE)
    big = big.rotate(v["roll"], resample=Image.BILINEAR, center=(C, C))
    img = big.crop((C - CX, C - CY, C - CX + W, C - CY + H))

    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).ellipse((CX - R, CY - R, CX + R, CY + R), fill=255)
    out = Image.new("RGB", (W, H), BLACK)
    out.paste(img, (0, 0), mask)
    d = ImageDraw.Draw(out)
    bezel(d)
    # fixed roll scale
    for a in (-60, -45, -30, -20, -10, 10, 20, 30, 45, 60):
        ln = 14 if abs(a) in (30, 60) else 8
        d.line([polar(R - ln, a), polar(R, a)], fill=WHITE, width=3)
    d.polygon([polar(R, 0), polar(R - 14, -5), polar(R - 14, 5)], fill=WHITE)
    # fixed aircraft symbol
    d.line((CX - 70, CY, CX - 25, CY), fill=YELLOW, width=5)
    d.line((CX + 25, CY, CX + 70, CY), fill=YELLOW, width=5)
    d.line((CX - 25, CY, CX - 25, CY + 10), fill=YELLOW, width=5)
    d.line((CX + 25, CY, CX + 25, CY + 10), fill=YELLOW, width=5)
    d.ellipse((CX - 4, CY - 4, CX + 4, CY + 4), fill=YELLOW)
    return out


# --- altimeter
def draw_altimeter(v):
    img = Image.new("RGB", (W, H), BLACK)
    d = ImageDraw.Draw(img)
    bezel(d)
    alt = v["alt"]
    ticks(d, 0, 980, 20, R - 2, R - 10, 1, val_to_deg=lambda x: x / 1000 * 360)
    ticks(d, 0, 900, 100, R - 2, R - 20, 3, val_to_deg=lambda x: x / 1000 * 360)
    for n in range(10):
        text_c(d, polar(R - 34, n * 36), str(n), F_BIG)
    # Kollsman window
    d.rectangle((CX + 34, CY - 12, CX + 92, CY + 12), fill=(30, 30, 30), outline=WHITE)
    text_c(d, (CX + 63, CY), f"{v['baro']:.2f}", F_SMALL)
    text_c(d, (CX, CY - 40), "ALT", F_SMALL)
    text_c(d, (CX, CY + 52), f"{alt:.0f} FT", F_SMALL, YELLOW)
    # 10,000 ft pointer (thin, with triangle)
    a10k = (alt % 100000) / 100000 * 360
    d.line([(CX, CY), polar(R - 6, a10k)], fill=WHITE, width=1)
    tri = polar(R - 4, a10k)
    d.polygon([tri, polar(R - 16, a10k - 3), polar(R - 16, a10k + 3)], fill=WHITE)
    needle(d, (alt % 10000) / 10000 * 360, R - 55, width=8, tail=8)   # thousands
    needle(d, (alt % 1000) / 1000 * 360, R - 14, width=4)             # hundreds
    return img


# --- turn coordinator
SLIP_SIGN = 1.0  # flip to -1.0 if the ball moves the wrong way


def draw_turn(v):
    img = Image.new("RGB", (W, H), BLACK)
    d = ImageDraw.Draw(img)
    bezel(d)
    # standard-rate marks (3 deg/s -> 20 deg tilt)
    for a in (-110, -90, 90, 110):
        d.line([polar(R - 18, a), polar(R - 2, a)], fill=WHITE, width=4)
    text_c(d, (CX - 80, CY + 28), "L", F_MED)
    text_c(d, (CX + 80, CY + 28), "R", F_MED)
    text_c(d, (CX, CY - 60), "TURN COORDINATOR", F_SMALL)
    text_c(d, (CX, CY + 90), "2 MIN", F_SMALL)
    # aircraft symbol, rotated
    tilt = max(-30.0, min(30.0, v["turn"] / 3.0 * 20.0))
    plane = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(plane)
    pd.line((CX - 85, CY, CX + 85, CY), fill=WHITE, width=6)
    pd.ellipse((CX - 10, CY - 10, CX + 10, CY + 10), fill=WHITE)
    pd.line((CX, CY - 10, CX, CY - 24), fill=WHITE, width=5)
    pd.line((CX - 22, CY + 18, CX + 22, CY + 18), fill=WHITE, width=4)
    plane = plane.rotate(-tilt, resample=Image.BILINEAR, center=(CX, CY))
    img.paste(plane, (0, 0), plane)
    # inclinometer
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((CX - 70, CY + 40, CX + 70, CY + 68), radius=14, fill=(20, 20, 20), outline=WHITE)
    d.line((CX - 14, CY + 40, CX - 14, CY + 68), fill=WHITE, width=2)
    d.line((CX + 14, CY + 40, CX + 14, CY + 68), fill=WHITE, width=2)
    bx = CX + max(-56.0, min(56.0, SLIP_SIGN * v["slip"] * 6.0))
    d.ellipse((bx - 11, CY + 43, bx + 11, CY + 65), fill=(10, 10, 10), outline=WHITE, width=2)
    return img


# --- heading indicator
_CARD = None


def _compass_card():
    global _CARD
    if _CARD is not None:
        return _CARD
    size = 2 * R
    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(card)
    for deg in range(0, 360, 5):
        ln = 16 if deg % 10 == 0 else 8
        d.line([polar(R - 2, deg), polar(R - 2 - ln, deg)], fill=WHITE, width=2)
    labels = {0: "N", 90: "E", 180: "S", 270: "W"}
    for deg in range(0, 360, 30):
        s = labels.get(deg, str(deg // 10))
        t = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        ImageDraw.Draw(t).text((20, 20), s, font=F_BIG, fill=WHITE, anchor="mm")
        t = t.rotate(-deg, resample=Image.BILINEAR)
        x, y = polar(R - 36, deg)
        card.paste(t, (int(x - 20), int(y - 20)), t)
    _CARD = card
    return card


def draw_heading(v):
    img = Image.new("RGB", (W, H), BLACK)
    hdg = v["hdg"] % 360
    card = _compass_card().copy()
    cd = ImageDraw.Draw(card)
    bug = v["hdg_bug"] % 360
    cd.polygon([polar(R - 2, bug - 5), polar(R - 2, bug + 5), polar(R - 12, bug)], fill=ORANGE)
    card = card.rotate(hdg, resample=Image.BILINEAR, center=(CX, CY))
    img.paste(card, (0, 0), card)
    d = ImageDraw.Draw(img)
    bezel(d)
    d.polygon([(CX, CY - R + 2), (CX - 7, CY - R - 10), (CX + 7, CY - R - 10)], fill=ORANGE)
    # aircraft symbol
    d.line((CX, CY - 30, CX, CY + 30), fill=ORANGE, width=5)
    d.line((CX - 30, CY - 4, CX + 30, CY - 4), fill=ORANGE, width=5)
    d.line((CX - 12, CY + 26, CX + 12, CY + 26), fill=ORANGE, width=4)
    d.rectangle((CX - 26, CY + 42, CX + 26, CY + 64), fill=(30, 30, 30), outline=WHITE)
    text_c(d, (CX, CY + 53), f"{hdg:03.0f}", F_MED, YELLOW)
    return img


# --- VSI (zero at 9 o'clock, +/-2000 fpm)
def vsi_deg(fpm):
    f = max(-2000, min(2000, fpm))
    return 270 + f / 2000 * 170


def draw_vsi(v):
    img = Image.new("RGB", (W, H), BLACK)
    d = ImageDraw.Draw(img)
    bezel(d)
    ticks(d, -2000, 2000, 100, R - 2, R - 10, 1, val_to_deg=vsi_deg)
    ticks(d, -2000, 2000, 500, R - 2, R - 20, 3, val_to_deg=vsi_deg)
    for f, s in ((0, "0"), (500, ".5"), (1000, "1"), (1500, "1.5"), (2000, "2"),
                 (-500, ".5"), (-1000, "1"), (-1500, "1.5")):
        text_c(d, polar(R - 36, vsi_deg(f)), s, F_MED)
    text_c(d, (CX - 42, CY - 30), "UP", F_SMALL)
    text_c(d, (CX - 42, CY + 30), "DN", F_SMALL)
    text_c(d, (CX + 34, CY - 22), "FPM", F_SMALL)
    text_c(d, (CX + 34, CY + 22), f"{v['vsi']:+.0f}", F_MED, YELLOW)
    needle(d, vsi_deg(v["vsi"]), R - 16)
    return img


INSTRUMENTS = [
    ("Airspeed", draw_asi),
    ("Attitude", draw_attitude),
    ("Altimeter", draw_altimeter),
    ("Turn coordinator", draw_turn),
    ("Heading", draw_heading),
    ("Vertical speed", draw_vsi),
]


def render(index, values, host):
    img = INSTRUMENTS[index][1](values)
    if values.get("_age", 0) > 3:
        no_data(img, host)
    return img


# ---------------------------------------------------------------- DirectOutput (FIP)

FIP_GUID = uuid.UUID("3E083CD8-6A37-4A58-80A8-3D6A2C07513E")
FLAG_SET_AS_ACTIVE = 0x1
SOFT_KEYS = [0x20 << i for i in range(6)]   # S1..S6


def find_dll(explicit=None):
    if explicit:
        return explicit
    candidates = []
    try:
        import winreg
        for root in (r"SOFTWARE\Logitech\DirectOutput", r"SOFTWARE\Saitek\DirectOutput"):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as k:
                    candidates.append(winreg.QueryValueEx(k, "DirectOutput")[0])
            except OSError:
                pass
    except ImportError:
        pass
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    candidates += [os.path.join(pf, "Logitech", "DirectOutput", "DirectOutput.dll"),
                   os.path.join(pf, "Saitek", "DirectOutput", "DirectOutput.dll")]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


class FIPManager:
    def __init__(self, dll_path, old_addpage=False, flip=True, verbose=False):
        import ctypes
        from ctypes import wintypes as wt
        self.ct = ctypes
        self.flip = flip
        self.verbose = verbose
        self.old_addpage = old_addpage
        self.lock = threading.Lock()
        self.devices = {}   # handle -> {"inst": int, "last": bytes or None}
        self.next_default = 0

        self.dll = ctypes.WinDLL(dll_path)
        HR = ctypes.c_long
        VP = ctypes.c_void_p
        DW = wt.DWORD
        self.EnumCB = ctypes.WINFUNCTYPE(None, VP, VP)
        self.DevCB = ctypes.WINFUNCTYPE(None, VP, ctypes.c_bool, VP)
        self.BtnCB = ctypes.WINFUNCTYPE(None, VP, DW, VP)
        self.PageCB = ctypes.WINFUNCTYPE(None, VP, DW, ctypes.c_bool, VP)

        def fn(names, *argtypes):
            for n in names:
                f = getattr(self.dll, n, None)
                if f is not None:
                    f.restype = HR
                    f.argtypes = list(argtypes)
                    return f
            return None

        class GUID(ctypes.Structure):
            _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16),
                        ("d3", ctypes.c_uint16), ("d4", ctypes.c_ubyte * 8)]
        self.GUID = GUID

        self.f_init = fn(["DirectOutput_Initialize"], ctypes.c_wchar_p)
        self.f_deinit = fn(["DirectOutput_Deinitialize"])
        self.f_regdev = fn(["DirectOutput_RegisterDeviceCallback",
                            "DirectOutput_RegisterDeviceChangeCallback"], self.DevCB, VP)
        self.f_enum = fn(["DirectOutput_Enumerate"], self.EnumCB, VP)
        self.f_type = fn(["DirectOutput_GetDeviceType"], VP, ctypes.POINTER(GUID))
        self.f_btn = fn(["DirectOutput_RegisterSoftButtonCallback",
                         "DirectOutput_RegisterSoftButtonChangeCallback"], VP, self.BtnCB, VP)
        self.f_page = fn(["DirectOutput_RegisterPageCallback",
                          "DirectOutput_RegisterPageChangeCallback"], VP, self.PageCB, VP)
        self.f_setimg = fn(["DirectOutput_SetImage"], VP, DW, DW, DW, VP)
        self.f_setled = fn(["DirectOutput_SetLed"], VP, DW, DW, DW)
        if old_addpage:   # older Saitek SDK: AddPage(hDevice, page, name, flags)
            self.f_addpage = ctypes.WINFUNCTYPE(HR, VP, DW, ctypes.c_wchar_p, DW)(
                ("DirectOutput_AddPage", self.dll))
        else:             # current Logitech SDK: AddPage(hDevice, page, flags)
            self.f_addpage = ctypes.WINFUNCTYPE(HR, VP, DW, DW)(
                ("DirectOutput_AddPage", self.dll))

        # keep callback objects alive
        self._dev_cb = self.DevCB(self._on_device)
        self._enum_cb = self.EnumCB(lambda h, c: self._on_device(h, True, c))
        self._btn_cb = self.BtnCB(self._on_buttons)
        self._page_cb = self.PageCB(lambda h, p, a, c: None)
        self._pressed = {}

    def log(self, *a):
        if self.verbose:
            print("[FIP]", *a, flush=True)

    def start(self):
        hr = self.f_init("FIP X-Plane Bridge")
        if hr < 0:
            raise RuntimeError(f"DirectOutput_Initialize failed (0x{hr & 0xFFFFFFFF:08X}). "
                               "Is the Saitek/Logitech DirectOutput service running?")
        if self.f_regdev:
            self.f_regdev(self._dev_cb, None)
        if self.f_enum:
            self.f_enum(self._enum_cb, None)

    def _is_fip(self, h):
        if not self.f_type:
            return True
        g = self.GUID()
        if self.f_type(h, self.ct.byref(g)) < 0:
            return False
        return uuid.UUID(bytes_le=bytes(g)) == FIP_GUID

    def _on_device(self, h, added, ctx):
        if not added:
            with self.lock:
                self.devices.pop(h, None)
            print("FIP disconnected", flush=True)
            return
        with self.lock:
            if h in self.devices:
                return
        if not self._is_fip(h):
            self.log("ignoring non-FIP device", h)
            return
        if self.old_addpage:
            hr = self.f_addpage(h, 0, "Six-pack", FLAG_SET_AS_ACTIVE)
        else:
            hr = self.f_addpage(h, 0, FLAG_SET_AS_ACTIVE)
        if hr < 0:
            print(f"AddPage failed (0x{hr & 0xFFFFFFFF:08X}). Try running with --old-addpage.",
                  flush=True)
        if self.f_btn:
            self.f_btn(h, self._btn_cb, None)
        if self.f_page:
            self.f_page(h, self._page_cb, None)
        with self.lock:
            inst = self.next_default % len(INSTRUMENTS)
            self.next_default += 1
            self.devices[h] = {"inst": inst, "last": None}
        self._leds(h, inst)
        print(f"FIP connected -> {INSTRUMENTS[inst][0]}", flush=True)

    def _leds(self, h, inst):
        if not self.f_setled:
            return
        for i in range(6):
            self.f_setled(h, 0, i + 1, 1 if i == inst else 0)

    def _on_buttons(self, h, buttons, ctx):
        prev = self._pressed.get(h, 0)
        new = buttons & ~prev
        self._pressed[h] = buttons
        self.log(f"buttons=0x{buttons:X}")
        for i, mask in enumerate(SOFT_KEYS):
            if new & mask:
                with self.lock:
                    if h in self.devices:
                        self.devices[h]["inst"] = i
                        self.devices[h]["last"] = None
                self._leds(h, i)

    def push(self, values, host):
        self.frames = getattr(self, "frames", 0)
        self.push_ms = getattr(self, "push_ms", 0.0)
        with self.lock:
            items = [(h, dict(s)) for h, s in self.devices.items()]
        for h, s in items:
            img = render(s["inst"], values, host)
            if self.flip:
                img = img.transpose(Image.FLIP_TOP_BOTTOM)
            buf = img.tobytes("raw", "BGR")
            if buf == s["last"]:
                continue
            cbuf = self.ct.create_string_buffer(buf, len(buf))
            t0 = time.perf_counter()
            hr = self.f_setimg(h, 0, 0, len(buf), cbuf)
            self.push_ms += (time.perf_counter() - t0) * 1000
            self.frames += 1
            if hr < 0:
                self.log(f"SetImage failed 0x{hr & 0xFFFFFFFF:08X}")
            with self.lock:
                if h in self.devices:
                    self.devices[h]["last"] = buf

    def stop(self):
        if self.f_deinit:
            self.f_deinit()


# ---------------------------------------------------------------- main

def preview(outdir):
    os.makedirs(outdir, exist_ok=True)
    sample = {"ias": 105, "pitch": 5, "roll": 15, "alt": 3450, "baro": 29.92,
              "turn": 3.0, "slip": 1.5, "hdg": 225, "hdg_bug": 250, "vsi": 700, "_age": 0}
    for i, (name, _) in enumerate(INSTRUMENTS):
        p = os.path.join(outdir, f"{i + 1}_{name.lower().replace(' ', '_')}.png")
        render(i, sample, "").save(p)
        print("wrote", p)


def parse_ports(spec):
    if not spec or spec.lower() == "none":
        return []
    ports = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            ports += list(range(int(a), int(b) + 1))
        elif part:
            ports.append(int(part))
    return ports


def main():
    ap = argparse.ArgumentParser(description="X-Plane -> Saitek FIP bridge over UDP")
    ap.add_argument("--xplane", help="IP address of the computer running X-Plane")
    ap.add_argument("--port", type=int, default=49000, help="X-Plane UDP port (default 49000)")
    ap.add_argument("--listen", default="49000-49005",
                    help="UDP ports to listen on for X-Plane Data Output (e.g. 49001 or 49000-49005; "
                         "'none' to turn off)")
    ap.add_argument("--fps", type=float, default=40, help="max screen updates per second (default 40)")
    ap.add_argument("--dll", help="path to DirectOutput.dll (found automatically if omitted)")
    ap.add_argument("--old-addpage", action="store_true",
                    help="use the older Saitek DirectOutput AddPage call")
    ap.add_argument("--no-flip", action="store_true",
                    help="don't flip the image (use if the picture is upside down)")
    ap.add_argument("--verbose", action="store_true", help="print button and error details")
    ap.add_argument("--preview", nargs="?", const="preview", metavar="DIR",
                    help="just save sample gauge images to DIR and exit")
    a = ap.parse_args()

    if a.preview:
        preview(a.preview)
        return
    if not a.xplane:
        ap.error("--xplane IP is required (the Steam Machine's IP address)")

    dll = find_dll(a.dll)
    if not dll:
        sys.exit("DirectOutput.dll not found. Install the Logitech/Saitek FIP driver, "
                 "or pass --dll \"C:\\path\\to\\DirectOutput.dll\".")
    print("Using", dll)

    link = XPlaneLink(a.xplane, a.port, listen_ports=parse_ports(a.listen), verbose=a.verbose)
    link.start()
    fip = FIPManager(dll, old_addpage=a.old_addpage, flip=not a.no_flip, verbose=a.verbose)
    fip.start()
    print(f"Listening to X-Plane at {a.xplane}:{a.port}. Press Ctrl+C to quit.", flush=True)

    period = 1.0 / max(1.0, a.fps)
    host = f"{a.xplane}:{a.port}"
    was_live = False
    last_status = time.time()
    prev = {"RREF": 0, "DATA": 0, "frames": 0, "pms": 0.0}
    try:
        while True:
            t0 = time.time()
            v = link.snapshot()
            live = v["_age"] < 3
            if live != was_live:
                print("X-Plane data: " + ("receiving" if live else "waiting..."), flush=True)
                was_live = live
            now = time.time()
            if now - last_status > 10:
                c = v["_counts"]
                dt = now - last_status
                frames = getattr(fip, "frames", 0)
                pms = getattr(fip, "push_ms", 0.0)
                print(f"Per second - RREF: {(c['RREF'] - prev['RREF']) / dt:.0f}, "
                      f"Data Output: {(c['DATA'] - prev['DATA']) / dt:.0f}, "
                      f"FIP frames: {(frames - prev['frames']) / dt:.0f}"
                      + (f" ({(pms - prev['pms']) / max(1, frames - prev['frames']):.0f} ms each)"
                         if frames > prev['frames'] else ""), flush=True)
                prev = {"RREF": c["RREF"], "DATA": c["DATA"], "frames": frames, "pms": pms}
                last_status = now
            fip.push(v, host)
            time.sleep(max(0.0, period - (time.time() - t0)))
    except KeyboardInterrupt:
        pass
    finally:
        link.stop()
        fip.stop()


if __name__ == "__main__":
    main()
