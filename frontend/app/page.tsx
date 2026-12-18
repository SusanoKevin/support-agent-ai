import Link from "next/link";
import type { ReactNode } from "react";
import { AskButton } from "@/components/home/AskButton";
import { SupportWidget } from "@/components/SupportWidget";

const REPO_URL = "https://github.com/SusanoKevin/support-agent-ai";
const AUTHOR_URL = "https://linkedin.com/in/susano-kevin/";
const REFUND_PROMPT = "I want a $30 refund on invoice in_m1. maya@example.com, last 4 is 4242";

// Numbers come from the repo: backend pytest, frontend vitest, scripts/live_eval.py (nightly-live.yml).
const PROOF = [
  { value: "350+", label: "backend tests, 95% coverage" },
  { value: "43", label: "live scenarios, run nightly" },
  { value: "0", label: "AI tools that can move money" },
  { value: "$0", label: "hosting, all free tiers" },
];

// Every claim here matches the code: the policy check in backend/app/tools/actions.py, the gates in
// backend/app/agent/guardrails.py, the handoff API in backend/app/agent/console.py (log D40 to D45).
const FEATURES = [
  { title: "Streaming chat with live steps", body: "Each turn shows what the agent is doing (checking your account, looking things up, filing a request) and every tool call with its input and result.", icon: "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z" },
  { title: "Live two-way voice", body: "Tap the mic to talk. Voice hands account work to the same chat agent on the same session, so it follows every rule the chat does.", icon: "M9 3h6v11H9zM5 11a7 7 0 0 0 14 0M12 18v3" },
  { title: "Answers grounded in policy", body: "Retrieval over the policy documents with a similarity gate. Answers cite the help articles they use, and an answer that promises an outcome is blocked before the customer sees it.", icon: "M4 5h11a3 3 0 0 1 3 3v12H7a3 3 0 0 1-3-3zM8 9h6M8 13h6" },
  { title: "People approve every refund", body: "The AI has no tool that moves money. It checks the request against policy from records, files a ticket for the Billing team with its triage note, and never promises the outcome.", icon: "M12 3l8 4v5c0 5-3.5 8-8 9-4.5-1-8-4-8-9V7zM9 12l2 2 4-4" },
  { title: "Human handoff API", body: "A helpdesk, CRM or ITSM tool plugs in through a small API: list the tickets the AI filed, read any chat in full, take it over, decide refunds. The AI stays silent until the chat is handed back.", icon: "M16 19v-1a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v1M9 10a3 3 0 1 0 0-6 3 3 0 0 0 0 6M22 19v-1a4 4 0 0 0-3-3.9" },
  { title: "Cost trace and live status", body: "Open the chart icon in the chat for latency, tokens and cost per step. The Status page shows reply times, handoffs and the nightly live check across every conversation.", icon: "M4 20V10M10 20V4M16 20v-7M22 20H2" },
];

const PIPELINE = [
  { step: "Understand", body: "A fast model labels the message: billing question, refund, account issue, or a request for a person." },
  { step: "Verify and look up", body: "Code checks the email and card digits, then searches policy with pgvector and reads the account's charges." },
  { step: "Check the answer", body: "Grounding and promise gates reject any draft that cites nothing or commits to an outcome." },
  { step: "A person decides", body: "Refunds and handoffs become tickets with a triage note. Only a person, through the API, writes a decision." },
];

const DEMO_ACCOUNTS = [
  { email: "maya@example.com", last4: "4242", account: "Pro, active", tryThis: "Ask for $30 back on invoice in_m1", prompt: REFUND_PROMPT },
  { email: "dev@example.com", last4: "1881", account: "Enterprise, active", tryThis: "Say you were charged twice", prompt: "I was charged twice this month. dev@example.com, last 4 is 1881" },
  { email: "sam@example.com", last4: "0007", account: "Free, expired", tryThis: "Ask for a refund", prompt: "I'd like a refund please. sam@example.com, last 4 is 0007" },
  { email: "lee@example.com", last4: "5150", account: "Pro, suspended", tryThis: "Ask about your plan", prompt: "What plan am I on? lee@example.com, last 4 is 5150" },
];

const STACK = ["Next.js 16", "React 19", "FastAPI", "Gemini + Live voice", "Supabase pgvector", "GitHub Actions"];

export default function Home() {
  return (
    <div className="relative min-h-dvh overflow-x-clip">
      <div aria-hidden className="pointer-events-none absolute inset-x-0 top-0 h-[44rem] bg-glow" />
      <div aria-hidden className="pointer-events-none absolute inset-x-0 top-0 h-[44rem] bg-grid" />

      <header className="glass sticky top-0 z-40 border-b border-line/60">
        <nav className="mx-auto flex max-w-6xl items-center gap-1 px-4 py-3 text-sm sm:gap-2 sm:px-6">
          <span className="bg-gradient-accent flex size-8 items-center justify-center rounded-lg text-sm font-bold text-white">S</span>
          <span className="ml-1 font-semibold">
            Support Agent<span className="hidden sm:inline"> AI</span>
          </span>
          <Link href="/help" className="ml-auto rounded-lg px-2.5 py-1.5 text-muted transition hover:bg-surface-2 hover:text-fg">Help</Link>
          <Link href="/status" className="rounded-lg px-2.5 py-1.5 text-muted transition hover:bg-surface-2 hover:text-fg">Status</Link>
          <a href={REPO_URL} aria-label="Source code on GitHub" className="flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-muted transition hover:bg-surface-2 hover:text-fg">
            <GitHubIcon />
            <span className="hidden sm:inline">Source</span>
          </a>
        </nav>
      </header>

      <main className="relative mx-auto max-w-6xl px-4 pb-32 sm:px-6">
        <section className="grid items-center gap-12 pt-12 pb-16 sm:pt-20 lg:grid-cols-[1.1fr_1fr] lg:gap-10">
          <div className="animate-fade-up text-center lg:text-left">
            <p className="inline-flex items-center gap-2 rounded-full border border-line bg-surface/70 px-3 py-1 text-xs text-muted">
              <span className="relative flex size-2">
                <span className="absolute inline-flex size-full animate-ping rounded-full bg-ok opacity-60 motion-reduce:hidden" />
                <span className="relative inline-flex size-2 rounded-full bg-ok" />
              </span>
              Live demo · chat and voice
            </p>
            <h1 className="mt-5 text-4xl leading-[1.08] font-semibold tracking-tight sm:text-6xl">
              An AI front desk that <span className="text-gradient">answers, routes</span>, and leaves every refund to a person.
            </h1>
            <p className="mx-auto mt-5 max-w-xl text-base text-muted sm:text-lg lg:mx-0">
              A billing and refunds support agent with retrieval, guardrails and a human handoff API. Try it in the chat: every step it takes is shown as it happens.
            </p>
            <div className="mt-8 flex flex-col justify-center gap-3 sm:flex-row lg:justify-start">
              <AskButton message={REFUND_PROMPT} className="bg-gradient-accent rounded-xl px-5 py-3 text-sm font-medium text-white shadow-lg shadow-accent/25 transition hover:brightness-110">
                Try a refund request
              </AskButton>
              <a href="#how" className="rounded-xl border border-line bg-surface/70 px-5 py-3 text-sm font-medium transition hover:border-accent">
                See how it decides
              </a>
            </div>
          </div>
          <ChatPreview />
        </section>

        <section aria-label="Project in numbers" className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {PROOF.map((p) => (
            <div key={p.label} className="rounded-2xl border border-line bg-surface/70 p-4 text-center">
              <p className="text-gradient text-3xl font-semibold tracking-tight">{p.value}</p>
              <p className="mt-1 text-xs text-muted">{p.label}</p>
            </div>
          ))}
        </section>

        <Section id="how" eyebrow="How it works" title="The model labels. Code decides.">
          <ol className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {PIPELINE.map((p, i) => (
              <li key={p.step} className="card-hover relative rounded-2xl border border-line bg-surface p-5">
                <span className="bg-gradient-accent flex size-8 items-center justify-center rounded-full text-sm font-semibold text-white">{i + 1}</span>
                <h3 className="mt-4 font-semibold">{p.step}</h3>
                <p className="mt-1.5 text-sm text-muted">{p.body}</p>
              </li>
            ))}
          </ol>
        </Section>

        <Section id="features" eyebrow="What it does" title="Built like a production support system">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {FEATURES.map((f) => (
              <article key={f.title} className="card-hover grid grid-cols-[auto_1fr] gap-x-4 rounded-2xl border border-line bg-surface p-5 sm:block">
                <span className="row-span-2 flex size-10 items-center justify-center rounded-xl bg-accent/10 text-accent">
                  <svg aria-hidden viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d={f.icon} />
                  </svg>
                </span>
                <h3 className="font-semibold sm:mt-4">{f.title}</h3>
                <p className="mt-1.5 text-sm text-muted">{f.body}</p>
              </article>
            ))}
          </div>
        </Section>

        <Section id="try" eyebrow="Try it" title="Demo accounts">
          <p className="-mt-3 mb-5 text-sm text-muted">Tap a card to open the chat with that request. All data is mock, and it resets when the demo server restarts or sleeps.</p>
          <div className="grid gap-3 sm:grid-cols-2">
            {DEMO_ACCOUNTS.map((a) => (
              <AskButton key={a.email} message={a.prompt} className="card-hover group rounded-2xl border border-line bg-surface p-5 text-left">
                <span className="flex items-center justify-between gap-3">
                  <span className="truncate font-mono text-sm">{a.email}</span>
                  <span className="shrink-0 rounded-full bg-surface-2 px-2.5 py-0.5 text-xs text-muted">{a.account}</span>
                </span>
                <span className="mt-1 block text-xs text-muted">
                  Card ending <span className="font-mono">{a.last4}</span>
                </span>
                <span className="mt-4 flex items-center justify-between text-sm">
                  <span>{a.tryThis}</span>
                  <span aria-hidden className="text-accent transition group-hover:translate-x-1">→</span>
                </span>
              </AskButton>
            ))}
          </div>
        </Section>

        <section className="mt-20 rounded-3xl border border-line bg-surface p-6 text-center sm:p-10">
          <h2 className="text-xl font-semibold sm:text-2xl">Read the code and the decisions behind it</h2>
          <p className="mx-auto mt-2 max-w-xl text-sm text-muted">Design decisions, eval results and the full test suite are on GitHub.</p>
          <ul className="mt-5 flex flex-wrap justify-center gap-2">
            {STACK.map((s) => (
              <li key={s} className="rounded-full border border-line bg-surface-2 px-3 py-1 text-xs text-muted">{s}</li>
            ))}
          </ul>
          <a href={REPO_URL} className="mt-6 inline-flex items-center gap-2 rounded-xl bg-fg px-5 py-3 text-sm font-medium text-bg transition hover:opacity-90">
            <GitHubIcon /> View on GitHub
          </a>
        </section>

        <footer className="mt-12 text-center text-xs text-muted">
          <p>Runs on free tiers, so the first reply after a quiet spell can take up to a minute.</p>
          <p className="mt-2">
            Built by <a href={AUTHOR_URL} className="underline hover:text-fg">Susano Kevin</a>.
          </p>
        </footer>
      </main>

      <SupportWidget />
    </div>
  );
}

function Section({ id, eyebrow, title, children }: { id: string; eyebrow: string; title: string; children: ReactNode }) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="mt-20 scroll-mt-20">
      <p className="text-xs font-medium tracking-widest text-accent uppercase">{eyebrow}</p>
      <h2 id={`${id}-title`} className="mt-2 mb-6 text-2xl font-semibold tracking-tight sm:text-3xl">{title}</h2>
      {children}
    </section>
  );
}

/** A still picture of one real flow (fixed text from backend/app/agent/templates.py), not a live chat. */
function ChatPreview() {
  return (
    <figure aria-label="Example conversation" className="animate-fade-up relative mx-auto w-full max-w-md [animation-delay:150ms]">
      <div aria-hidden className="bg-gradient-accent absolute -inset-1 rounded-[1.75rem] opacity-30 blur-2xl" />
      <div className="relative overflow-hidden rounded-3xl border border-line bg-surface shadow-2xl">
        <div className="flex items-center gap-2 border-b border-line px-4 py-3">
          <span className="bg-gradient-accent flex size-7 items-center justify-center rounded-lg text-xs font-bold text-white">S</span>
          <span className="text-sm font-semibold">Support Agent</span>
          <span className="ml-auto text-[11px] text-muted">Example</span>
        </div>
        <div className="flex flex-col gap-3 p-4 text-sm">
          <p className="bg-gradient-accent ml-auto max-w-[85%] rounded-2xl rounded-br-sm px-3.5 py-2 text-white">{REFUND_PROMPT}</p>
          <div className="flex flex-wrap gap-1.5">
            {["Checking your account", "Checking your charges", "Filing your request"].map((s) => (
              <span key={s} className="inline-flex items-center gap-1 rounded-full border border-line bg-surface-2 px-2 py-0.5 text-[11px] text-muted">
                <span className="text-ok">✓</span> {s}
              </span>
            ))}
          </div>
          <div className="rounded-xl border border-line bg-surface-2 px-3 py-2 font-mono text-[11px] text-muted">
            check_refund_policy(charge: in_m1, amount: 30.00) → filed for review
          </div>
          <p className="max-w-[92%] rounded-2xl rounded-bl-sm bg-surface-2 px-3.5 py-2 leading-relaxed">
            I&apos;ve filed your request for a refund of $30.00 on invoice in_m1 with our Billing team. Your ticket number is tk_3f9a1c2b7e. A member of the team reviews every refund request.
          </p>
        </div>
      </div>
    </figure>
  );
}

function GitHubIcon() {
  return (
    <svg aria-hidden viewBox="0 0 24 24" className="size-4" fill="currentColor">
      <path d="M12 2a10 10 0 0 0-3.2 19.5c.5.1.7-.2.7-.5v-1.7c-2.8.6-3.4-1.3-3.4-1.3-.5-1.2-1.1-1.5-1.1-1.5-.9-.6.1-.6.1-.6 1 .1 1.5 1 1.5 1 .9 1.5 2.4 1.1 2.9.8.1-.7.4-1.1.6-1.3-2.2-.3-4.6-1.1-4.6-5 0-1.1.4-2 1-2.7-.1-.3-.4-1.3.1-2.7 0 0 .8-.3 2.8 1a9.6 9.6 0 0 1 5 0c1.9-1.3 2.8-1 2.8-1 .5 1.4.2 2.4.1 2.7.6.7 1 1.6 1 2.7 0 3.9-2.3 4.7-4.6 5 .4.3.7.9.7 1.9V21c0 .3.2.6.7.5A10 10 0 0 0 12 2z" />
    </svg>
  );
}
