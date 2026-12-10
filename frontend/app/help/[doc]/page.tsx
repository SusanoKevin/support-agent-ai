import { Suspense } from "react";
import { HelpArticleView } from "@/components/help/HelpArticleView";
import { HELP_DOCS } from "@/lib/citations";

export function generateStaticParams(): { doc: string }[] {
  return [...HELP_DOCS].map((doc) => ({ doc }));
}

// Params are read inside Suspense, which Cache Components needs for a request-time value.
export default function HelpArticlePage({ params }: PageProps<"/help/[doc]">) {
  return (
    <Suspense fallback={<p className="text-sm text-muted">Loading article...</p>}>
      <Article params={params} />
    </Suspense>
  );
}

async function Article({ params }: { params: PageProps<"/help/[doc]">["params"] }) {
  const { doc } = await params;
  return <HelpArticleView doc={doc} />;
}
