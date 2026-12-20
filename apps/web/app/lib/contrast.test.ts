import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";

// Keep small labels, counts, statuses and input hints legible in either
// scheme. This exercises the shared palette, not arbitrary user themes.
const css = readFileSync(new URL("../styles/foundation.css", import.meta.url), "utf8");
const pairs = [...css.matchAll(/--([\w-]+): light-dark\(#([a-f0-9]+), #([a-f0-9]+)\)/g)];
function rgb(hex: string) {
  const digits = hex.length === 3 ? hex.replace(/./g, "$&$&") : hex;
  return [0, 2, 4].map(index => parseInt(digits.slice(index, index + 2), 16));
}
function luminance(color: number[]) {
  const [r, g, b] = color.map(value => {
    const x = value / 255;
    return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4;
  });
  return r * 0.2126 + g * 0.7152 + b * 0.0722;
}
function check(fg: number[], bg: number[], text: string) {
  const a = luminance(fg) + 0.05, b = luminance(bg) + 0.05;
  const ratio = Math.max(a, b) / Math.min(a, b);
  assert.ok(ratio >= 4.5, text + " " + ratio.toFixed(3));
}
for (const theme of ["light", "dark"]) {
  test(theme + " theme maintains contrast for small text, selected rows and status badges", () => {
    const palette = Object.fromEntries(pairs.map(pair => [pair[1], rgb(pair[theme === "light" ? 2 : 3])]));
    check(palette["on-primary"], palette.primary, "Primary action");
    const states = ["quiet", "positive", "warning", "danger", "info", "accent"];
    for (const surface of ["nav", "page", "panel", "well", "raised", "hover", "selected"]) {
      const bg = palette[surface];
      for (const key of ["ink", "secondary", "faint", ...states]) {
        const fg = palette[key];
        check(fg, bg, key + " on " + surface);
        if (states.includes(key)) {
          const badge = bg.map((c, i) => Math.round(c * 0.91 + fg[i] * 0.09));
          check(fg, badge, key + " badge on " + surface);
        }
      }
    }
  });
}
