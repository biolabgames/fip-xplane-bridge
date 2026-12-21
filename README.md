# FIP X-Plane Bridge

Free bridge that drives Saitek / Logitech Flight Instrument Panels (FIPs) on a Windows PC
from X-Plane 11/12 running on another computer (e.g. a Steam Machine / Linux), over UDP.

- Uses X-Plane's built-in UDP interface (port 49000) - **nothing is installed in X-Plane**.
- Six-pack: airspeed, attitude, altimeter, turn coordinator, heading, vertical speed.
- Soft keys **S1-S6** on each FIP choose the instrument; the lit key shows the active one.
- Several FIPs are supported; each starts on the next instrument in the list.
- Shows "NO DATA FROM X-PLANE" if nothing arrives for 3 seconds.

## Setup (Windows PC)

1. Install the Logitech/Saitek **Flight Instrument Panel driver** (Logitech support site).
   Plug the FIP in when the installer asks. This installs `DirectOutput.dll` and the
   DirectOutput service, which this program uses.
   Do **not** run SPAD.neXt or FIMS at the same time - only one program can drive the FIP.
2. Install **Python 3 (64-bit)** from python.org. Tick "Add python.exe to PATH".
3. Open Command Prompt in this folder and run:
   ```
   py -m pip install pillow
   ```
4. Edit `start.bat` and set `XPLANE_IP` to the Steam Machine's IP address.
5. Double-click `start.bat`. On first run, allow Python through Windows Firewall
   (**Private networks**).

## Setup (Steam Machine / X-Plane)

The bridge gets data two ways and uses whichever works:

1. **Asking X-Plane (RREF)** - nothing to set up. X-Plane answers on UDP port 49000.
   Gives the most accurate gauges (indicated altitude, baro setting, heading bug).
2. **X-Plane Data Output** - in X-Plane **Settings → Data Output**, tick the
   **Network via UDP** column for rows **3, 4, 17, 18 and 20**, and set the destination to the
   Windows PC's IP, port **49001**. The bridge listens on 49000-49005.

Give the Steam Machine a fixed IP (DHCP reservation on your router).

### Windows Firewall

Run this once in an **administrator** Command Prompt so X-Plane's packets get in:

```
netsh advfirewall firewall add rule name="FIP X-Plane bridge" dir=in action=allow protocol=UDP localport=49000-49005
```

If you clicked "Cancel" on the firewall prompt the first time Python ran, Windows made a
*block* rule for Python. Open "Windows Defender Firewall with Advanced Security" →
Inbound Rules, find the **Python** rules with a red block icon, and delete them.

## Options

```
py fip_xplane.py --xplane 192.168.1.60 [--port 49000] [--listen 49001-49005] [--fps 20]
                 [--dll "C:\path\DirectOutput.dll"] [--old-addpage] [--no-flip] [--verbose]
py fip_xplane.py --preview      # save sample gauge PNGs to .\preview and exit
```

## Smoothness

Every 10 seconds the console prints rates per second, e.g.
`Per second - RREF: 60, Data Output: 0, FIP frames: 38 (6 ms each)`.

- **RREF or Data Output is low (under ~30)** - X-Plane is the limit. For Data Output, raise
  the **UDP rate** at the top of X-Plane's Data Output screen (e.g. 60/sec). RREF is capped by
  X-Plane's own frame rate.
- **FIP frames is low but data is high** - the PC or USB is the limit. A high "ms each" means the
  FIP's USB link is slow: plug it straight into the PC, not a hub.
- `--fps` sets the maximum screen rate (default 40).

## Troubleshooting

| Problem | Fix |
|---|---|
| "DirectOutput.dll not found" | Reinstall the FIP driver, or pass `--dll` with the full path. |
| "DirectOutput_Initialize failed" | Start the "Saitek DirectOutput" / "Logitech DirectOutput" service (services.msc). Close SPAD.neXt/FIMS. |
| "AddPage failed", or crash right after "FIP connected" | Your driver uses the older SDK call: run with `--old-addpage`. |
| Picture upside down | Add `--no-flip`. |
| Soft keys do nothing | Run with `--verbose`, press S1-S6 and note the `buttons=0x...` values; the program expects 0x20, 0x40, 0x80, 0x100, 0x200, 0x400 (edit `SOFT_KEYS` in the script if yours differ). |
| "NO DATA FROM X-PLANE" | Watch the console: every 10 s it prints how many packets arrived, and it names each computer packets come from. **0 everywhere** → Windows Firewall (see above) or wrong IP. **Data Output > 0 but still no data** → tick rows 3, 4, 17, 18, 20. |
| Turn coordinator ball moves the wrong way | Set `SLIP_SIGN = -1.0` in the script. |
| Python says the DLL is "not a valid Win32 application" | Use 64-bit Python (the driver installs a 64-bit DLL). |

## Notes

- Needles are drawn from the pilot-side gauge datarefs, so instrument failures in X-Plane
  show on the FIP. Pitch/roll come from the flight model.
- This works alongside the NLR/Motion Systems motion connector and Xsaitekpanels -
  they use different ports/devices.
