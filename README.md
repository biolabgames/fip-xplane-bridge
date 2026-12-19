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

- Nothing to install. X-Plane listens for UDP requests on port 49000 by default.
- If no data arrives, check X-Plane **Settings → Network**: the UDP port should be 49000 and
  incoming network connections must be allowed.
- Give the Steam Machine a fixed IP (DHCP reservation on your router).

## Options

```
py fip_xplane.py --xplane 192.168.1.60 [--port 49000] [--fps 20]
                 [--dll "C:\path\DirectOutput.dll"] [--old-addpage] [--no-flip] [--verbose]
py fip_xplane.py --preview      # save sample gauge PNGs to .\preview and exit
```

## Troubleshooting

| Problem | Fix |
|---|---|
| "DirectOutput.dll not found" | Reinstall the FIP driver, or pass `--dll` with the full path. |
| "DirectOutput_Initialize failed" | Start the "Saitek DirectOutput" / "Logitech DirectOutput" service (services.msc). Close SPAD.neXt/FIMS. |
| "AddPage failed", or crash right after "FIP connected" | Your driver uses the older SDK call: run with `--old-addpage`. |
| Picture upside down | Add `--no-flip`. |
| Soft keys do nothing | Run with `--verbose`, press S1-S6 and note the `buttons=0x...` values; the program expects 0x20, 0x40, 0x80, 0x100, 0x200, 0x400 (edit `SOFT_KEYS` in the script if yours differ). |
| "NO DATA FROM X-PLANE" | Check the IP, that X-Plane is in a flight, network settings above, and that a firewall isn't blocking UDP 49000 on the Steam Machine. |
| Turn coordinator ball moves the wrong way | Set `SLIP_SIGN = -1.0` in the script. |
| Python says the DLL is "not a valid Win32 application" | Use 64-bit Python (the driver installs a 64-bit DLL). |

## Notes

- Needles are drawn from the pilot-side gauge datarefs, so instrument failures in X-Plane
  show on the FIP. Pitch/roll come from the flight model.
- This works alongside the NLR/Motion Systems motion connector and Xsaitekpanels -
  they use different ports/devices.
