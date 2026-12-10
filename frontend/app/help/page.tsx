"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { fetchHelp, type HelpIndexEntry } from "@/lib/api";

export default function HelpIndexPage() {
  const [articles, setArticles] = useState<HelpIndexEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchHelp<{ articles: HelpIndexEntry[] }>()
      .then((r) => setArticles(r.articles))
      .catch((e: unknown) => setError(e instanceof Error ? e.message : "The help center is unavailable."));
  }, []);

  return (
    <>
      <h1 className="text-2xl font-semibold tracking-tight">Help Center</h1>
      <p className="mt-1 text-sm text-muted">How billing, refunds and plans work. Ask the assistant in the corner if you can&apos;t find it here.</p>
      {error && <p role="alert" className="mt-6 text-sm text-bad">{error}</p>}
      {!articles && !error && <p className="mt-6 text-sm text-muted">Loading articles...</p>}
      <div className="mt-6 grid gap-3 sm:grid-cols-2">
        {articles?.map((a) => (
          <Link key={a.doc} href={`/help/${a.doc}`} className="rounded-2xl border border-line bg-surface p-5 hover:border-accent">
            <h2 className="font-semibold">{a.title}</h2>
            <p className="mt-1 text-xs text-muted">{a.sections.join(" · ")}</p>
          </Link>
        ))}
      </div>
    </>
  );
}
