"use strict";
// All artwork and interface icons are bundled for offline use.
const drawings = {
  grid:'<rect x="3" y="3" width="7" height="7" rx="1.6"/><rect x="14" y="3" width="7" height="7" rx="1.6"/><rect x="3" y="14" width="7" height="7" rx="1.6"/><rect x="14" y="14" width="7" height="7" rx="1.6"/>',
  flask:'<path d="M9 3h6m-5 0v6l-6 9.5Q3 21 6 21h12q3 0 2-2.5L14 9V3M7 14h10"/>',
  rows:'<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M11 8h6m-6 4h6m-6 4h6M7 8h.3M7 12h.3M7 16h.3"/>',
  bars:'<path d="M4 20V10m6 10V4m6 16v-8m5 8H2"/>',
  compare:'<path d="M3 7h17l-4-4m5 14H4l4 4M7 4 4 7l3 3m10 4 3 3-3 3"/>',
  workflow:'<rect x="3" y="3" width="7" height="6" rx="1.5"/><rect x="14" y="15" width="7" height="6" rx="1.5"/><path d="M6.5 9v5a4 4 0 0 0 4 4H14M14 6h6m-3-3v6"/>',
  layers:'<path d="m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5"/>',
  adjust:'<path d="M3 7h4m4 0h10M3 17h10m4 0h4"/><circle cx="9" cy="7" r="2.5"/><circle cx="15" cy="17" r="2.5"/>',
  guide:'<path d="M12 6C9 4 5 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1v14"/>',
  panel:'<rect x="2.5" y="4" width="19" height="16" rx="2.5"/><path d="M9 4v16"/>',
  arrow:'<path d="M4 12h15m-6-6 6 6-6 6"/>',
  left:'<path d="m14 6-6 6 6 6"/>',right:'<path d="m10 6 6 6-6 6"/>',down:'<path d="m6 9 6 6 6-6"/>',
  up:'<path d="m6 15 6-6 6 6"/>',sort:'<path d="m8 9 4-4 4 4m-8 6 4 4 4-4"/>',
  search:'<circle cx="10.5" cy="10.5" r="7"/><path d="m16 16 5 5"/>',
  sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
  moon:'<path d="M20.8 14.2A9 9 0 0 1 9.9 3.3a9 9 0 1 0 10.9 10.9z"/>',
  help:'<circle cx="12" cy="12" r="9"/><path d="M9 9a3 3 0 1 1 5.1 2.1C13.2 12 12 12 12 14m0 3v.1"/>',
  info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.3"/>',
  display:'<rect x="2.5" y="4" width="19" height="13" rx="2.4"/><path d="M12 17v4m-4 0h8"/>',
  cpu:'<rect x="5" y="5" width="14" height="14" rx="2"/><path d="M9 2v3m6-3v3m4 4h3m-3 6h3m-7 4v3m-6-3v3M2 15h3M2 9h3"/><rect x="9" y="9" width="6" height="6" rx="1"/>',
  date:'<rect x="3" y="5" width="18" height="16" rx="2.7"/><path d="M3 10h18M8 3v4m8-4v4"/>',
  download:'<path d="M12 3v12m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/>',
  plus:'<path d="M4 12h16M12 4v16"/>',close:'<path d="m6 6 12 12M6 18 18 6"/>',
  check:'<path d="m5 12 5 5 9-10"/>',pass:'<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
  fail:'<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6m0-6-6 6"/>',
  shield:'<path d="M12 2c3 2 6 3 8 3v6q0 7-8 11-8-4-8-11V5q4 0 8-3z"/><path d="m8.5 12 2.5 2.5 5-5"/>',
  clock:'<circle cx="12" cy="12" r="9"/><path d="M12 6.5V12l4 2.5"/>',
  money:'<circle cx="12" cy="12" r="9"/><path d="m8.5 7.5 3.5 4 3.5-4M12 11v6m-3-6h6m-6 3h6"/>',
  play:'<path d="M6 4v16l14-8z"/>',repeat:'<path d="M4 12a8 8 0 0 1 14-5l2 2m0-5v5h-5M20 12a8 8 0 0 1-14 5l-2-2m0 5v-5h5"/>',
  filter:'<path d="M3 5h18l-7 8v6l-4 2v-8z"/>',copy:'<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 8V5q0-2-2-2H5Q3 3 3 5v9q0 2 2 2h3"/>',
  box:'<path d="m3 7 9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5"/>',
  file:'<path d="M5 3h9l5 5v13H5zM14 3v6h5M8 13h8M8 17h6"/>',
  alert:'<path d="M12 3 1.8 20.4h20.4zM12 9v4m0 3v.4"/>',
  target:'<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
  bolt:'<path d="m14 2-11 12h8l-1 8 11-12h-8z"/>',
  code:'<path d="m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16"/>'
};
function icon(name,n=18) {
  return `<svg class="ico" aria-hidden="true" width="${n}" height="${n}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">${drawings[name]||drawings.box}</svg>`;
}
const logo = `<svg aria-hidden="true" viewBox="0 0 40 38" class="mark">
  <path fill="#5759ee" d="M1 32.5 16.3 3.9a3.5 3.5 0 0 1 6.2 0l3.2 6.3-12.2 22.3a3 3 0 0 1-2.7 1.6H2.1Q.3 34.1 1 32.5Z"/>
  <path fill="#3436bc" d="m17.7 24.8 5.6-10.2 4.2 10.2Z"/>
  <path fill="#8f90ff" d="M17.4 25h10.5l-6.2-12.4a10 10 0 0 1-.4-9.7l17.4 29.5q1 1.7-1.2 1.7h-13a3.8 3.8 0 0 1-3.2-1.9Z"/>
</svg>`;
function avatar(a,index=0) {
  const glyph = {
    atlas:logo,
    qwen:'<svg class="mark" viewBox="0 0 36 36" fill="none" aria-hidden="true"><path d="M29 21a12.3 12.3 0 1 0-8 8" stroke="#7551f4" stroke-width="6.2" stroke-linecap="round"/><path d="m15 15 8 1 11 16-7.8-.7Z" fill="#7551f4"/></svg>',
    kimi:'<svg class="mark" viewBox="0 0 36 36" fill="none" aria-hidden="true"><path d="M8 5v26m19-18L10 22m7-4 12 12" stroke="currentColor" stroke-width="6" stroke-linecap="butt" stroke-linejoin="round"/><circle cx="26" cy="6" r="4.2" fill="#4276ff"/></svg>'
  };
  const custom=Object.hasOwn(glyph,a.kind);
  return `<span class="agent-avatar${custom?'':' fallback'}" style="--metric:${color(index)}">${custom?glyph[a.kind]:icon('box',17)}</span>`;
}
