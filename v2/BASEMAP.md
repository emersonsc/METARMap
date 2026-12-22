# Basemap data

`basemap.json` contains simplified Natural Earth public-domain vector geometry.
Source: [Natural Earth vector repository](https://github.com/nvkelso/natural-earth-vector/tree/master/geojson).
License: [Natural Earth public domain terms](https://www.naturalearthdata.com/about/terms-of-use/).

- `land`: `ne_110m_land.geojson`
- `borders`: `ne_110m_admin_0_boundary_lines_land.geojson`
- `regions`: `ne_110m_admin_1_states_provinces_lines.geojson`
- `lakes`: `ne_50m_lakes.geojson`

Downloaded December 22, 2026 from the repository's master branch. The compact JSON preserves
geometry types and coordinates (rounded to four decimal places), dropping feature attributes.
It is rendered locally; no map tile service or external JavaScript is required.
Boundaries are approximate; administrative subdivisions are limited by the source dataset.
Station locations come from AWC observations and metadata, not the basemap. The map is
supplemental and is not a sectional chart or suitable for navigation.
