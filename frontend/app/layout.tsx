import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import "./globals.css";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

const DESCRIPTION =
  "A billing and refunds support agent: streaming chat and live voice, policy retrieval with guardrails, and a human handoff API. Every refund is decided by a person.";

export const metadata: Metadata = {
  title: { default: "Support Agent AI", template: "%s · Support Agent AI" },
  description: DESCRIPTION,
  openGraph: { title: "Support Agent AI", description: DESCRIPTION, type: "website" },
};

// The browser's own bar matches the page in either system theme (globals.css holds the same colours).
export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f6f7f9" },
    { media: "(prefers-color-scheme: dark)", color: "#090a0f" },
  ],
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}>
      <body className="min-h-full">{children}</body>
    </html>
  );
}
