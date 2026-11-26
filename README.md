# Flight deck

Go / no-go preflight page for Part 107 drone work: weather, cloud base, daylight, GPS conditions, FAA airspace and LAANC grid, ADS-B traffic (range view and 3D view), a daily checklist and a camera view.

- **Phone / anywhere:** open the GitHub Pages link. Weather, airspace and 3D work directly. Traffic comes from internet ADS-B (adsb.lol, OpenSky), which lags and misses low-flying aircraft, so it can never produce a GO on its own.
- **Mac / Pi:** `python3 serve.py` (add `--lan` to reach it from other devices). On a Pi running readsb / dump1090-fa / tar1090, the local receiver is used automatically and takes priority over the internet feed.

Advisory only. You are PIC: authorization comes from LAANC or FAA DroneZone, and TFRs/NOTAMs still need a check in B4UFLY or your LAANC app.

Data: Open-Meteo, NWS, NOAA SWPC, FAA ADDS (Class Airspace, Special Use Airspace, UAS Facility Map), USGS imagery, adsb.lol (ODbL), OpenSky Network. 3D engine: CesiumJS (Apache-2.0).
