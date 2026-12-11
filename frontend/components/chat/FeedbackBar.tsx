"use client";
import { useState } from "react";
import { sendFeedback } from "@/lib/api";

type Rating = "yes" | "no" | null;

type Props = { sessionId: string };

/** "Did this solve it?" under the chat (log D68). A "no" points to a person instead of ending the conversation. */
export function FeedbackBar({ sessionId }: Props) {
  const [rating, setRating] = useState<Rating>(null);
  const [error, setError] = useState<string | null>(null);

  function rate(resolved: boolean) {
    setError(null);
    sendFeedback(sessionId, resolved)
      .then(() => setRating(resolved ? "yes" : "no"))
      .catch((e: unknown) => setError(e instanceof Error ? e.message : "We couldn't save that. Please try again."));
  }

  const thanks = rating === "yes" ? "Thanks, glad that helped." : "Sorry it didn't. Ask for a person and we'll pass it to our team.";
  return (
    <div className="flex items-center gap-2 border-t border-line px-3 py-1.5 text-xs text-muted">
      {rating === null ? (
        <>
          <span>Did this solve it?</span>
          <button onClick={() => rate(true)} className="rounded-full border border-line px-2.5 py-0.5 hover:border-accent hover:text-fg">Yes</button>
          <button onClick={() => rate(false)} className="rounded-full border border-line px-2.5 py-0.5 hover:border-accent hover:text-fg">No</button>
          {error && <span role="alert" className="text-bad">{error}</span>}
        </>
      ) : (
        <span role="status">
          {thanks}{" "}
          <button onClick={() => setRating(null)} className="underline hover:text-fg">Change</button>
        </span>
      )}
    </div>
  );
}
