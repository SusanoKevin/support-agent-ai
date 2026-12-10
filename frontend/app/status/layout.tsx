import type { Metadata } from "next";
import { SiteHeader } from "@/components/SiteHeader";

export const metadata: Metadata = {
  title: "Status",
  description: "How the support agent is doing: reply times, handoffs, errors, cost and the nightly live check.",
};

export default function StatusLayout({ children }: LayoutProps<"/status">) {
  return (
    <div className="relative min-h-dvh overflow-x-clip">
      <div aria-hidden className="pointer-events-none absolute inset-x-0 top-0 h-80 bg-glow" />
      <SiteHeader section="Status" href="/status" width="max-w-4xl" />
      <main className="relative mx-auto max-w-4xl px-4 pt-8 pb-16 sm:px-6">{children}</main>
    </div>
  );
}
