"use client";

import { useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import ThemeSwitcher from "./ThemeSwitcher";

const LINKS = [
  { href: "/", label: "Today" },
  { href: "/chalkboard", label: "Training week" },
  { href: "/nutrition", label: "Nutrition" },
  { href: "/activities", label: "Activities" },
  { href: "/trends", label: "Trends" },
  { href: "/ingestion", label: "Data" }
];

export default function SiteNav() {
  const path = usePathname() || "/";
  const [open, setOpen] = useState(false);
  const active = (href) => (href === "/" ? path === "/" : path.startsWith(href));
  return (
    <header className="cc-nav">
      <div className="cc-nav-inner">
        <Link href="/" className="cc-brand">
          Corre Cortes
        </Link>
        <button type="button" className="cc-menu-btn" aria-expanded={open} aria-controls="cc-main-nav" onClick={() => setOpen(!open)}>
          {open ? "Close" : "Menu"}
        </button>
        <nav aria-label="Main" id="cc-main-nav" data-open={open ? "true" : "false"}>
          {LINKS.map((link) => (
            <Link key={link.href} href={link.href} onClick={() => setOpen(false)} aria-current={active(link.href) ? "page" : undefined}>
              {link.label}
            </Link>
          ))}
        </nav>
        <ThemeSwitcher />
      </div>
    </header>
  );
}
