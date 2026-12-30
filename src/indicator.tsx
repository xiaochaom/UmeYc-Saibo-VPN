import { findSP, getGamepadNavigationTrees } from "@decky/ui";

// White foreground from the installed Saibo icon, cropped to the mark.
const mark = "M1240 2085 c-163 -37 -280 -96 -387 -198 -68 -64 -81 -84 -138 -202 -97 -199 -180 -450 -230 -701 -55 -269 -18 -387 146 -463 186 -87 534 -79 829 18 109 37 303 137 388 201 103 77 174 157 215 240 30 60 32 72 32 165 0 84 -4 107 -22 141 -42 79 -76 107 -191 160 -2 1 7 35 20 75 33 107 31 214 -6 294 -48 106 -160 201 -302 255 -77 29 -257 37 -354 15z m241 -105 c103 -29 176 -131 154 -217 -6 -25 -7 -24 -29 24 -50 106 -158 127 -326 64 -121 -46 -220 -158 -220 -249 0 -54 22 -97 60 -117 33 -17 126 -20 164 -5 92 35 293 30 400 -10 185 -70 236 -257 129 -471 -108 -216 -416 -384 -731 -396 -151 -7 -229 10 -290 63 -70 59 -91 165 -51 259 l12 30 7 -52 c11 -75 46 -132 100 -161 39 -21 54 -23 115 -19 91 7 243 57 342 114 95 54 185 140 220 211 22 45 25 61 20 109 -7 67 -29 101 -83 128 -33 17 -58 20 -154 19 -63 0 -165 -4 -225 -9 -102 -7 -114 -6 -152 13 -84 43 -118 113 -111 223 13 183 205 387 418 443 65 17 180 20 231 6z";
const box = "43 43 170 170";
const transform = "translate(0 256) scale(.1 -.1)";
export function SaiboLogo() {
  return <svg width="1.25em" height="1.25em" viewBox={box} aria-hidden="true">
    <path fill="white" transform={transform} d={mark} />
  </svg>;
}

const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="' + box + '">' +
  '<path fill="white" transform="' + transform + '" d="' + mark + '"/></svg>';
const logo = "data:image/svg+xml," + encodeURIComponent(svg);
// Steam's current and legacy WirelessIcon classes, with localized fallbacks.
const wifi = ["._6wYSYVl65Jg-", "._3alLbwNuYFj9rbo1Lh31eQ", '[class*="WirelessIcon"]',
  '[aria-label="网络"]', '[aria-label="Network"]', '[aria-label="互联网"]', '[aria-label="Internet"]'];

function headerDocuments() {
  const docs = new Set<Document>([document]);
  try {
    const main = findSP()?.document;
    if (main) docs.add(main);
  } catch { /* The main window is still loading. */ }
  try {
    for (const tree of getGamepadNavigationTrees() || []) {
      const id = tree.id ?? tree.m_ID;
      if (!["QuickAccess-NA", "GamepadUI_Full_Root", "root_1_"].includes(id)) continue;
      const doc = tree.Root?.Element?.ownerDocument ?? tree.m_Root?.m_element?.ownerDocument ?? tree.m_window?.document;
      if (doc) docs.add(doc);
    }
  } catch { /* Navigation trees are rebuilt when opening the side menu. */ }
  return docs;
}

export function headerIndicator() {
  const icons = new Map<Element, HTMLImageElement>();
  let timer: number | undefined;
  let title = "";
  function update() {
    const current = new Set<Element>();
    for (const doc of headerDocuments()) {
      for (const header of Array.from(doc.querySelectorAll('[id="header"]'))) {
        const network = wifi.map(selector => header.querySelector(selector)).find(Boolean);
        if (!network) continue;
        const anchor = network.closest('[role="link"]') ?? network;
        if (!header.contains(anchor)) continue;
        current.add(anchor);
        let icon = icons.get(anchor);
        if (!icon) {
          icon = doc.createElement("img");
          icon.src = logo;
          icon.alt = "赛博加速中";
          icon.dataset.saiboIndicator = "true";
          icon.style.cssText = "height:1.25em;width:1.25em;object-fit:contain;flex:none;align-self:center;margin:0 .35em;pointer-events:none";
          icons.set(anchor, icon);
        }
        if (icon.title !== title) icon.title = title;
        if (icon.nextElementSibling !== anchor) anchor.before(icon);
      }
    }
    for (const [anchor, icon] of icons) {
      if (!current.has(anchor)) {
        icon.remove();
        icons.delete(anchor);
      }
    }
  }
  return (target: string) => {
    title = target;
    if (!target) {
      if (timer !== undefined) window.clearInterval(timer);
      timer = undefined;
      icons.forEach(icon => icon.remove());
      icons.clear();
    } else if (timer === undefined) {
      timer = window.setInterval(update, 750);
      update();
    }
  };
}
