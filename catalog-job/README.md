# Daily channel list

`.github/workflows/daily-catalog.yml` runs every day (and on demand from the Actions tab):

1. downloads the current IPTV-org channel list (`app.sync`, sources in `config/sources.json`),
2. exports it (`app.export`) and removes channels whose streams do not answer (`app.prune`),
3. publishes it here:
   - `catalog/mazharion-catalog.json`: the full list the Android / Google TV and iPhone apps download once a day,
   - `catalog.json`, `catalog-meta.json`, `catalog-part-N.json` at the root: the VIDAA app (https streams only),
   - `iphone/catalog.json`.

The checks run on GitHub's servers (USA), so a channel blocked only outside the USA can be dropped for a day.
`app/` is a copy of the MAZHARION TV backend (`backend/app`). Copy it again after backend changes.
