"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { fetchHelp, type HelpArticle } from "@/lib/api";

const TIER_NAMES: Record<string, string> = { free: "Free", pro: "Pro", enterprise: "Enterprise" };
const ALL_TIERS = 3;

/** Loads one help article from the backend, the same text the AI cites (log D45). */
export function HelpArticleView({ doc }: { doc: string }) {
  const [article, setArticle] = useState<HelpArticle | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchHelp<HelpArticle>(doc)
      .then(setArticle)
      .catch((e: unknown) => setError(e instanceof Error ? e.message : "The help center is unavailable."));
  }, [doc]);

  useEffect(() => {
    // The article loads after the page, so jump to the linked section once it exists.
    const id = window.location.hash.slice(1);
    if (article && id) document.getElementById(id)?.scrollIntoView({ block: "start" });
  }, [article]);

  if (error) {
    return (
      <p role="alert" className="text-sm text-bad">
        {error} <Link href="/help" className="text-accent underline">Back to the Help Center</Link>
      </p>
    );
  }
  if (!article) return <p className="text-sm text-muted">Loading article...</p>;

  return (
    <article>
      <h1 className="text-2xl font-semibold tracking-tight">{article.title}</h1>
      <nav aria-label="Sections" className="mt-3 flex flex-wrap gap-2">
        {article.sections.map((s) => (
          <a key={s.slug} href={`#${s.slug}`} className="rounded-full border border-line px-3 py-1 text-xs text-muted hover:border-accent hover:text-fg">
            {s.heading}
          </a>
        ))}
      </nav>
      <div className="mt-6 grid gap-4">
        {article.sections.map((s) => (
          <section key={s.slug} id={s.slug} className="scroll-mt-6 rounded-2xl border border-line bg-surface p-5 target:border-accent">
            <h2 className="font-semibold">{s.heading}</h2>
            {s.tiers.length < ALL_TIERS && (
              <p className="mt-0.5 text-[11px] text-muted">Applies to: {s.tiers.map((t) => TIER_NAMES[t] ?? t).join(", ")}</p>
            )}
            <p className="mt-2 text-sm leading-relaxed">{s.text}</p>
          </section>
        ))}
      </div>
    </article>
  );
}
