// Builds the static website into dist/ for static hosts such as Vercel: copies index.html, css/,
// js/ and data/, and zips extension/ into dist/fontlens-extension.zip. No dependencies (Node 22+).
import { cpSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { crc32, deflateRawSync } from 'node:zlib';

const root = join(import.meta.dirname, '..');
const out = join(root, 'dist');
rmSync(out, { recursive: true, force: true });
mkdirSync(out);
cpSync(join(root, 'index.html'), join(out, 'index.html'));
for (const dir of ['css', 'js', 'data']) cpSync(join(root, dir), join(out, dir), { recursive: true });

// ---- a minimal zip writer (deflate, no zip64) ----
const files = [];
(function walk(dir) {
  for (const name of readdirSync(dir).sort()) {
    if (name.startsWith('.')) continue;
    const p = join(dir, name);
    statSync(p).isDirectory() ? walk(p) : files.push(p);
  }
})(join(root, 'extension'));

const locals = [], centrals = [];
let offset = 0;
for (const p of files) {
  const name = Buffer.from(`fontlens-extension/${relative(join(root, 'extension'), p).split('\\').join('/')}`);
  const data = readFileSync(p);
  const comp = deflateRawSync(data, { level: 9 });
  const crc = crc32(data);
  const head = Buffer.alloc(30);
  head.writeUInt32LE(0x04034b50, 0); head.writeUInt16LE(20, 4); head.writeUInt16LE(0x0800, 6); head.writeUInt16LE(8, 8);
  head.writeUInt32LE(0, 10); head.writeUInt32LE(crc, 14); head.writeUInt32LE(comp.length, 18); head.writeUInt32LE(data.length, 22);
  head.writeUInt16LE(name.length, 26); head.writeUInt16LE(0, 28);
  const cen = Buffer.alloc(46);
  cen.writeUInt32LE(0x02014b50, 0); cen.writeUInt16LE(20, 4); cen.writeUInt16LE(20, 6); cen.writeUInt16LE(0x0800, 8); cen.writeUInt16LE(8, 10);
  cen.writeUInt32LE(0, 12); cen.writeUInt32LE(crc, 16); cen.writeUInt32LE(comp.length, 20); cen.writeUInt32LE(data.length, 24);
  cen.writeUInt16LE(name.length, 28); cen.writeUInt32LE(offset, 42);
  locals.push(head, name, comp);
  centrals.push(cen, name);
  offset += head.length + name.length + comp.length;
}
const cdir = Buffer.concat(centrals);
const end = Buffer.alloc(22);
end.writeUInt32LE(0x06054b50, 0); end.writeUInt16LE(files.length, 8); end.writeUInt16LE(files.length, 10);
end.writeUInt32LE(cdir.length, 12); end.writeUInt32LE(offset, 16);
writeFileSync(join(out, 'fontlens-extension.zip'), Buffer.concat([...locals, cdir, end]));
console.log(`dist/ ready: site + fontlens-extension.zip (${files.length} files)`);
