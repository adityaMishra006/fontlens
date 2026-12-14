// Groups Google Fonts families whose Latin letters are the same design, e.g. "Anek Latin",
// "Anek Telugu", "Anek Kannada" (one design published per script) or derivatives such as
// "Huninn" (from Varela Round). Two families are grouped when their regular styles have
// near-identical glyph metrics, ink area and ink profiles for the letters and digits.
//
// Runs as the last step of build-dataset.mjs, or standalone (re-uses data/ without downloading):
//   node group-families.mjs [--report]
// Adds `g` (index of the group's most popular family) to each grouped family in fonts-index.json.

import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const LIMITS = { metrics: 4, area: 0.03, profile: 0.05 }; // mean per-glyph differences

export function groupFamilies(index, metrics, profiles, { report = false } = {}) {
  const NC = index.chars.length, F = index.fields, PC = index.pchars.length, PS = index.rowBins + index.colBins;
  const pairs = [...index.pchars].map((ch, pi) => [index.chars.indexOf(ch), pi]);

  function distance(sa, sb) {
    let m = 0, a = 0, p = 0, n = 0;
    for (const [ci, pi] of pairs) {
      const oa = (sa * NC + ci) * F, ob = (sb * NC + ci) * F;
      if (metrics[oa] < 0 || metrics[ob] < 0) continue;
      for (let k = 0; k < 5; k++) m += Math.abs(metrics[oa + k] - metrics[ob + k]) / 5;
      a += Math.abs(metrics[oa + 5] - metrics[ob + 5]) / Math.max(1, metrics[oa + 5], metrics[ob + 5]);
      const qa = (sa * PC + pi) * PS, qb = (sb * PC + pi) * PS;
      let d = 0;
      for (let k = 0; k < PS; k++) d += Math.abs(profiles[qa + k] - profiles[qb + k]);
      p += d / 255 / 2;
      n++;
    }
    return n < 50 ? null : { metrics: m / n, area: a / n, profile: p / n };
  }

  // Compare only families whose regular styles have nearly the same total advance width.
  const fams = index.families;
  const width = fams.map(f => {
    let s = 0;
    for (const [ci] of pairs) s += Math.max(0, metrics[(f.s * NC + ci) * F]);
    return s;
  });
  const order = fams.map((_, i) => i).sort((x, y) => width[x] - width[y]);
  const parent = fams.map((_, i) => i);
  const find = i => (parent[i] === i ? i : (parent[i] = find(parent[i])));
  const near = [];
  for (let a = 0; a < order.length; a++) {
    for (let b = a + 1; b < order.length && width[order[b]] - width[order[a]] <= width[order[a]] * 0.01; b++) {
      const i = order[a], j = order[b];
      if (fams[i].w[0] !== fams[j].w[0]) continue; // regular weights must agree
      const d = distance(fams[i].s, fams[j].s);
      if (!d) continue;
      const same = d.metrics <= LIMITS.metrics && d.area <= LIMITS.area && d.profile <= LIMITS.profile;
      if (same) parent[find(i)] = find(j);
      else if (report && d.metrics <= LIMITS.metrics * 3 && d.profile <= LIMITS.profile * 3) near.push([fams[i].f, fams[j].f, d]);
    }
  }

  const groups = new Map();
  fams.forEach((f, i) => { const r = find(i); if (!groups.has(r)) groups.set(r, []); groups.get(r).push(i); });
  let grouped = 0, count = 0;
  for (const f of fams) delete f.g;
  for (const members of groups.values()) {
    if (members.length < 2) continue;
    const leader = members.reduce((x, y) => (fams[y].p < fams[x].p ? y : x));
    for (const m of members) fams[m].g = leader;
    grouped += members.length; count++;
  }
  if (report) {
    for (const members of groups.values()) if (members.length > 1) console.log('  ' + members.map(i => fams[i].f).join(' = '));
    console.log('\nNear misses (not grouped):');
    for (const [x, y, d] of near.slice(0, 40)) console.log(`  ${x} ~ ${y}  metrics ${d.metrics.toFixed(1)} area ${d.area.toFixed(3)} profile ${d.profile.toFixed(3)}`);
  }
  return { groups: count, families: grouped };
}

// Standalone run
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const DATA = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'data');
  const index = JSON.parse(await fs.readFile(path.join(DATA, 'fonts-index.json'), 'utf8'));
  const m = await fs.readFile(path.join(DATA, 'fonts-metrics.bin'));
  const p = await fs.readFile(path.join(DATA, 'fonts-profiles.bin'));
  const res = groupFamilies(index, new Int16Array(m.buffer, m.byteOffset, m.length / 2), new Uint8Array(p), { report: process.argv.includes('--report') });
  await fs.writeFile(path.join(DATA, 'fonts-index.json'), JSON.stringify(index));
  console.log(`Grouped ${res.families} families into ${res.groups} designs`);
}
