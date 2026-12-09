import "./globals.css";
import "./design.css";
import { cookies } from "next/headers";
import SiteNav from "./SiteNav";

export const metadata = {
  title: "Corre Cortes",
  description: "Local Garmin and training dashboard backed by SQLite."
};

const THEMES = ["evergreen", "slate", "night"];

// The chosen theme is a cookie, read here so the first paint already has it (no script, no flash). See ThemeSwitcher.
export default async function RootLayout({ children }) {
  const saved = (await cookies()).get("cc-theme")?.value;
  // Night is the default for everyone. A saved choice always wins. (System light/dark is deliberately not consulted: Night is the chosen look, and the switcher is one click away.)
  const theme = THEMES.includes(saved) ? saved : "night";
  return (
    <html lang="en" data-theme={theme} suppressHydrationWarning>
      <body>
        <a className="cc-skip" href="#main">Skip to content</a>
        <SiteNav />
        <div id="main">{children}</div>
      </body>
    </html>
  );
}
