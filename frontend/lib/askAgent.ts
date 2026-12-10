/** Lets any button on the page open the support chat and send a question (the home page's "Try this" cards). */

const ASK_EVENT = "support:ask";

const defaultTarget = (): EventTarget => globalThis as unknown as EventTarget;

export function askAgent(message: string, target: EventTarget = defaultTarget()): void {
  const text = message.trim();
  if (text) target.dispatchEvent(new CustomEvent<string>(ASK_EVENT, { detail: text }));
}

/** Returns the cleanup function, for a useEffect. */
export function onAskAgent(listener: (message: string) => void, target: EventTarget = defaultTarget()): () => void {
  const handle = (event: Event) => listener((event as CustomEvent<string>).detail);
  target.addEventListener(ASK_EVENT, handle);
  return () => target.removeEventListener(ASK_EVENT, handle);
}
