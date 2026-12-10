import type { Metadata } from "next";
import { SiteHeader } from "@/components/SiteHeader";
import { SupportWidget } from "@/components/SupportWidget";

export const metadata: Metadata = {
  title: "Help Center",
  description: "Billing, refund, plan and troubleshooting articles. The support assistant links to these.",
};

export default function HelpLayout({ children }: LayoutProps<"/help">) {
  return (
    <div className="relative min-h-dvh overflow-x-clip">
      <div aria-hidden className="pointer-events-none absolute inset-x-0 top-0 h-80 bg-glow" />
      <SiteHeader section="Help Center" href="/help" width="max-w-3xl" />
      <main className="relative mx-auto max-w-3xl px-4 pt-8 pb-32 sm:px-6">{children}</main>
      <SupportWidget />
    </div>
  );
}
