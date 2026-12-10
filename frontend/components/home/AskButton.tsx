"use client";
import type { ReactNode } from "react";
import { askAgent } from "@/lib/askAgent";

type Props = {
  message: string;
  className?: string;
  children: ReactNode;
};

/** Opens the support chat and sends `message`, so a visitor can try a scenario in one tap. */
export function AskButton({ message, className, children }: Props) {
  return (
    <button type="button" onClick={() => askAgent(message)} className={className}>
      {children}
    </button>
  );
}
