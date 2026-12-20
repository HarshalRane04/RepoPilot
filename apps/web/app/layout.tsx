import type { Metadata, Viewport } from "next";
import { GeistSans } from "geist/font/sans";
import { GeistMono } from "geist/font/mono";
import { publicApiBaseUrl } from "../lib/http";
import "./globals.css";

export const metadata: Metadata = {
  title: "RepoPilot",
  description: "Local-first GitHub issue planning, agent execution and patch review with evidence for each change.",
  icons: { icon: "/pilot.svg" },
};

export const viewport: Viewport = { width: "device-width", initialScale: 1, colorScheme: "dark light" };

const restoreTheme = `try {
  const theme = localStorage.getItem('repopilot.theme');
  if (['light','dark','system'].includes(theme)) document.documentElement.dataset.theme = theme;
} catch {}`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return <html lang="en" className={`${GeistSans.variable} ${GeistMono.variable}`} suppressHydrationWarning>
    <head><script dangerouslySetInnerHTML={{ __html: restoreTheme }} /></head>
    <body data-api-base={publicApiBaseUrl()}>{children}</body>
  </html>;
}
