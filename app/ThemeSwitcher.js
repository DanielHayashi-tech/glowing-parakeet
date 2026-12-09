"use client";

import { useEffect, useState } from "react";

// Compare looks without code changes: pick a theme here, or open any page with ?theme=evergreen | slate | night.
// The choice is only a data-theme attribute on <html> plus a cookie (read by app/layout.js), so removing it later means deleting this file and the theme blocks in design.css.
export const THEMES = [
  { id: "evergreen", label: "Evergreen (warm)" },
  { id: "slate", label: "Slate (cool)" },
  { id: "night", label: "Night (dark)" }
];

export default function ThemeSwitcher() {
  const [theme, setTheme] = useState("night");
  useEffect(() => {
    // ?theme=slate on any page applies and remembers that theme.
    const asked = new URLSearchParams(window.location.search).get("theme");
    if (asked && THEMES.some((t) => t.id === asked)) apply(asked);
    else setTheme(document.documentElement.dataset.theme || "night");
  }, []);
  function apply(next) {
    document.documentElement.dataset.theme = next;
    document.cookie = `cc-theme=${next}; path=/; max-age=31536000; samesite=lax`;
    setTheme(next);
  }
  function choose(event) {
    apply(event.target.value);
  }
  return (
    <label className="cc-note">
      <span className="cc-sr">Theme</span>
      <select className="cc-theme" value={theme} onChange={choose} aria-label="Theme">
        {THEMES.map((t) => (
          <option key={t.id} value={t.id}>
            {t.label}
          </option>
        ))}
      </select>
    </label>
  );
}
