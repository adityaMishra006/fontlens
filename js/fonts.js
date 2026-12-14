// FontLens font metadata.
// The open-licence catalogue (all Google Fonts with Latin support) lives in data/fonts-index.json,
// built by tools/build-dataset.mjs. This file holds proprietary system fonts, which are matched
// only when installed on the visitor's device, plus shared labels and helpers.

const sys = (family, cat, foundry, alts) => ({
  family, cat, weights: [400, 700], licence: 'Proprietary', free: false, system: true,
  foundry, alts,
  src: `https://www.myfonts.com/search?query=${encodeURIComponent(family)}`,
});

export const SYSTEM_FONTS = [
  sys('Arial', 'sans', 'Monotype', ['Arimo', 'Roboto', 'Inter']),
  sys('Helvetica', 'sans', 'Linotype', ['Arimo', 'Inter', 'Roboto']),
  sys('Verdana', 'sans', 'Microsoft', ['Noto Sans', 'PT Sans', 'Open Sans']),
  sys('Trebuchet MS', 'sans', 'Microsoft', ['Fira Sans', 'Ubuntu', 'PT Sans']),
  sys('Segoe UI', 'sans', 'Microsoft', ['Open Sans', 'Noto Sans', 'Inter']),
  sys('Impact', 'display', 'Monotype', ['Anton', 'Oswald', 'Bebas Neue']),
  sys('Times New Roman', 'serif', 'Monotype', ['Tinos', 'PT Serif', 'Libre Baskerville']),
  sys('Georgia', 'serif', 'Microsoft', ['Gelasio', 'Merriweather', 'Lora']),
  sys('Courier New', 'mono', 'Monotype', ['Cousine', 'Courier Prime', 'Space Mono']),
];

export const LICENCES = {
  'OFL-1.1': 'SIL Open Font License 1.1. Free for personal and commercial use, including web embedding.',
  'Apache-2.0': 'Apache License 2.0. Free for personal and commercial use.',
  'MIT': 'MIT License. Free for personal and commercial use.',
  'CC0-1.0': 'Public domain (CC0). Free for any use.',
  'Font Squirrel': 'Listed by Font Squirrel as free for commercial use. Each family has its own licence: read it on the font page before use.',
  'OFL': 'SIL Open Font License 1.1. Free for personal and commercial use, including web embedding.',
  'Apache 2.0': 'Apache License 2.0. Free for personal and commercial use.',
  'UFL': 'Ubuntu Font Licence 1.0. Free for personal and commercial use; modified versions must be renamed.',
  'Proprietary': 'Commercial licence. Bundled with an operating system, which does not cover web embedding or redistribution. Check the foundry before commercial use.',
};

export const GENERIC = { sans: 'sans-serif', serif: 'serif', mono: 'monospace', display: 'sans-serif', script: 'cursive' };

export const CATEGORY_LABEL = { sans: 'Sans serif', serif: 'Serif', mono: 'Monospace', display: 'Display', script: 'Script' };

export const SOURCE_LABEL = { google: 'Google Fonts', fontsource: 'Fontsource', fontsquirrel: 'Font Squirrel', custom: 'FontLens', system: 'System' };

// Where a browser can load the font from to show previews: Google Fonts, the Fontsource CDN, or nowhere.
export const fontsourceUrl = (id, w) => `https://cdn.jsdelivr.net/fontsource/fonts/${id}@latest/latin-${w}-normal.woff2`;

// Builds a font object for a dataset entry (Google Fonts, Fontsource, Font Squirrel or admin-added).
export function googleFont(entry) {
  const source = entry.src || 'google';
  return {
    family: entry.f, cat: entry.c, weights: entry.w, licence: entry.l, free: entry.l !== 'Proprietary', system: false,
    foundry: entry.fd || SOURCE_LABEL[source], popularity: entry.p, source,
    web: source === 'google' ? { kind: 'google' } : source === 'fontsource' ? { kind: 'fontsource', id: entry.id } : null,
    src: entry.u || `https://fonts.google.com/specimen/${entry.f.replace(/ /g, '+')}`,
  };
}

export function googleCssUrl(fonts, text) {
  const fam = fonts.map(f => `family=${encodeURIComponent(f.family).replace(/%20/g, '+')}:wght@${[...f.weights].sort((a, b) => a - b).join(';')}`).join('&');
  return `https://fonts.googleapis.com/css2?${fam}${text ? `&text=${encodeURIComponent(text)}` : '&display=swap'}`;
}

export function cssSnippet(font, weight) {
  const generic = GENERIC[font.cat] || 'sans-serif';
  if (font.css) return font.css; // from the server
  if (font.web?.kind === 'fontsource') {
    return `@font-face {\n  font-family: '${font.family}';\n  font-weight: ${weight};\n  font-display: swap;\n  src: url(${fontsourceUrl(font.web.id, weight)}) format('woff2');\n}\n\n` +
      `font-family: '${font.family}', ${generic};\nfont-weight: ${weight};`;
  }
  if (font.free && font.web?.kind !== 'google' && !font.system) {
    return `/* Download ${font.family} from ${font.src} and self-host it with @font-face. */\n` +
      `font-family: '${font.family}', ${generic};\nfont-weight: ${weight};`;
  }
  if (font.free) {
    const fam = encodeURIComponent(font.family).replace(/%20/g, '+');
    return `<link href="https://fonts.googleapis.com/css2?family=${fam}:wght@${weight}&display=swap" rel="stylesheet">\n\n` +
      `font-family: '${font.family}', ${generic};\nfont-weight: ${weight};`;
  }
  const alt = font.alts?.[0];
  return `/* ${font.family} is proprietary. Free metric-compatible fallback: ${alt} */\n` +
    `font-family: '${font.family}', '${alt}', ${generic};\nfont-weight: ${weight};`;
}
