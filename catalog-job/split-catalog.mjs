// VIDAA TVs cannot load the 3+ MB catalog.json in one piece: split it into catalog-meta.json + catalog-part-N.json.
// usage: node scripts/split-catalog.mjs <catalog.json> <outDir> [channelsPerPart]
// VIDAA pages are https, so the TV blocks http:// streams: those links (and channels left with none) are dropped.
import fs from "node:fs";
import path from "node:path";
const [src, out, per = "800"] = process.argv.slice(2);
const cat = JSON.parse(fs.readFileSync(src, "utf8"));
const size = Number(per);
const chans = cat.channels.map((c) => ({ ...c, s: c.s.filter((st) => String(st[1]).startsWith("https:")) })).filter((c) => c.s.length > 0);
const parts = Math.ceil(chans.length / size);
for (let i = 0; i < parts; i++) fs.writeFileSync(path.join(out, `catalog-part-${i}.json`), JSON.stringify(chans.slice(i * size, (i + 1) * size)));
fs.writeFileSync(path.join(out, "catalog-meta.json"), JSON.stringify({ ...cat, channels: [], parts }));
console.log(`catalog split: ${chans.length} of ${cat.channels.length} channels (https only) in ${parts} parts`);
