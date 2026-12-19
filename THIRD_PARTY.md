# Third-party components

- **BRouter** (https://github.com/abrensch/brouter), MIT License, Copyright (c) Arndt Brenschede and contributors.
  `brouter/profiles/lookups.dat`, `road.brf` (from `fastbike-lowtraffic.brf`), `gravel.brf` (by quaelnix), `mtb.brf` (by Poutnik)
  and `path.brf` (from `trekking.brf`) come from BRouter 1.7.11's `profiles2/`. `path.brf` and `mtb.brf` add activepath overlays,
  marked with comments. The BRouter engine itself is downloaded by `bin/install-brouter` and is not part of this repo.
- **Leaflet** 1.9.4 (BSD-2-Clause) is loaded from unpkg by the share page.
- **Map data** © OpenStreetMap contributors, ODbL. Routing tiles are downloaded from brouter.de. Basemap tiles come from tile.openstreetmap.org
  (see the [OSM tile usage policy](https://operations.osmfoundation.org/policies/tiles/)).
- Geocoding uses the US Census geocoder, Photon (komoot) and Nominatim. Stops and names come from the Overpass API.

## Instrument Sans
`static/InstrumentSans.ttf` and `static/instrument-sans-*.woff2`: Instrument Sans by Instrument, licensed under the SIL Open Font License 1.1 (`static/OFL-InstrumentSans.txt`).

## CyclOSM
Bike-map tiles come from CyclOSM (https://www.cyclosm.org), hosted by OpenStreetMap France. Map data © OpenStreetMap contributors (ODbL). Tiles are requested at view time and cached for preview images; follow their tile usage policy.
