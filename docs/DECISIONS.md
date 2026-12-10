# Design decisions

Comments in the code cite entries like `(log D40)` or `(review M1)`. This file is where those references resolve. Each entry says what was chosen and why, as the system stands today. Numbers come from the build's engineering log, so there are gaps: this file holds only the entries the code points to.

| Prefix | Meaning |
|---|---|
| D | Design decision |
| L | Known limitation |
| F | Fix for a bug found in testing |
| B, M | Findings from code review passes (B = bug, M = medium-severity issue) |
| P | Proposal that was later built (each names what it became) |

## Decisions

### D3. Voice connects browser to Gemini directly
The backend mints a short-lived, single-use token and the browser opens the Gemini Live session itself, so audio never round-trips through a free-tier backend and the real API key never reaches the browser. See D28 for the token and D29 for how voice reaches the agent's tools.

### D19. Refund policy rules
The policy documents cover duplicate charges, dissatisfaction refunds (30-day window, one per 90 days), charges after cancellation, refund method and timing, refunds not received, appeals, chargebacks, per-charge limits, who can request a refund, and asking for a person. Anything involving money or account state is enforced in code (`tools/actions._refund_block`), not left to the model. Writing the rules exposed a loophole: "up to $50 per request" let two $40 requests pass on one charge, so limits apply per charge, across all requests.

### D25. Fail fast instead of hanging
SDK retries are off and model calls time out at 20 seconds. The SDK's built-in retries had turned one 503 into a 90-second silent wait (F5). Fast failures (429, 5xx, network) fall back to the other model; timeouts do not, because two slow calls would stack.

### D27. Live scenario sweep
`backend/scripts/live_eval.py` runs scenarios from `docs/test_scenarios.md` against the real model and database. Unit tests use a scripted classifier, so they cannot catch gaps in what the real model extracts; the first sweep found two bugs every unit test missed. Results are in `docs/EVAL_RESULTS.md`.

### D28. Voice token and wire protocol
`POST /api/voice/token` returns a token that must be opened within 60 seconds, ends the session after 30 minutes, and locks the model, system prompt, output mode, transcriptions and the single tool, so a modified client cannot change them. The browser uses a raw WebSocket to the v1alpha constrained endpoint with the token in `access_token`, because browsers cannot set headers on a WebSocket. Model names were probed with a real connect, since the models list shows no Live models for this key.

### D29. Voice delegates to the chat agent
The Live model has exactly one tool, `ask_support_agent`. The browser answers it by running a normal `/api/chat` turn on the same session and handing the reply back to be spoken. Voice therefore inherits every guard, template and gate, and shares memory with chat. Exposing the individual tools to voice was rejected because every rule would have to be rebuilt for it. This is the chat-supervisor pattern from OpenAI's realtime agents demo.

### D38. Impostor signals hold a request for a person
Email plus the last 4 card digits proves someone knows the details, not that they are the customer. `assess_risk` scores four signals: several accounts tried in one session (3), a new device (1), a refund right after verifying (1), pressure language (1, labelled by the model). A score of 3 holds the request as a high-priority `risk_review`. A score, not "any signal", because the weak signals fire on almost every honest demo request. The model only labels pressure; weights and the threshold are code.

### D39. The account holder is told about every request
After a refund request is filed or held, `notify_account_holder` writes a notice to the email on the account record, never one typed in chat, with a "wasn't you?" line. If an impostor gets past every check, the real customer hears about it. The outbox is simulated in memory. A failed notice shows in the trace but never hides the reply.

### D40. The AI has no authority
The AI answers, verifies, reads records and files tickets. No model tool moves money. `check_refund_policy` runs every refund rule in a fixed order and writes nothing; its verdict becomes the ticket's triage note, hidden from the answer model. Only `decide_refund` and `resolve_ticket`, reached through the handoff API, write a decision, and they re-check the rules for the amount approved. The customer's reply is the same text whatever the verdict. Why: the public failures of support bots (Moffatt v. Air Canada, a dealership bot agreeing to sell a car for $1) all came from a bot that could commit the company.

### D41. Human takeover
A person can take over a chat through the handoff API. In `human` mode `run_turn` records the customer's message and makes no model call, the widget disables voice, and the voice token route returns 409, so the AI never talks over a person. The widget polls for the person's messages. Handing back returns the chat to the AI with the person's lines in its history.

### D42. Full transcript kept apart from the prompt
`agent/transcripts.py` keeps every message per session (customer, AI, person, system) for the people reading it. The model's prompt still uses only the last few turns. Ticket summaries mask email and card digits.

### D43. Promise gate
`guardrails.promise_gate` blocks answers that commit to an outcome ("you'll receive", "you're eligible", "I'll refund", "guarantee"). A blocked answer is regenerated once, then escalated. Policy facts ("refunds typically appear within 5 to 10 business days") pass. Only the message written when a person decides may state an outcome.

### D44. Tickets routed to a team in code
Refund and charge reasons go to Billing; identity failures, risk holds and security or legal topics to Account Security; tool failures and unanswered troubleshooting questions to Technical Support; the rest to Support. Enterprise refund requests are high priority.

### D45. Help center the AI links to
`/help` renders the same policy files the retriever indexes, one section per rule. Each citation in an answer links to its section. The policy text says the AI cannot issue, approve or promise a refund.

### D46. Internal notes on decisions
A decision carries a customer-facing note and an optional `internal_note` for finance and audit that the customer never sees.

### D59. Replies follow what the customer just said
Identity, charge and small-talk replies are still fixed text chosen by code, but the text depends on what the message contained and how many tries are left, instead of one string for every case. Half of the identity details is kept until the other half arrives. A mismatch counts the tries left without saying whether the email or the digits were wrong, so the reply never confirms which emails have accounts. After the lockout the reply says correct details are not checked either. "Thanks" after the first turn gets a short reply, not the introduction. As a catch-all, the same fixed question twice in a row adds a way out ("just say person"), and a third time goes to a person as `stuck_in_loop`. Small talk and "try again later" errors may repeat, and the guard is off while a ticket is open, since a person is already the way out.

### D60. A different issue gets its own ticket
While a ticket is open, the same kind of request again waits for the person. A different one (a billing question during a refund ticket, or a refund after asking for a person) is handled normally and gets its own ticket if it needs a person. Tickets for the same issue are still reused.

### D61. Help that works for customers who are not comfortable with computers
From testing the agent as an 80-year-old customer. Model answers can no longer claim or offer an action the agent cannot take ("I have passed your details to the team", "I can send you a reset link"): the agent files and sends nothing itself, so both are blocked and the answer is rewritten. "Do you mean my PIN?" gets a fixed explanation instead of a ticket, a glossary of everyday words (invoice, ticket number, seats) is part of the help center, and a question the help articles do not cover gets one request to rephrase before it becomes a ticket. Messages the classifier labels small talk are looked up when they are really a question or a problem. A question still waiting for an answer is asked again after "thanks" or "sorry", never dropped. Phone requests get a straight answer: there is no phone line, and the reply comes in this chat. "Did you fix it?" with a ticket open gets the ticket's status. Step labels, dates and answers use everyday words.

### D62. Monitoring across conversations
Every AI turn writes one row: how long it took, which models answered and whether a backup was used, whether an answer had to be rewritten, any escalation or error, and the cost. There is no message text and no account detail, so the table holds nothing personal. Writing happens after the customer already has the reply, and a failed write never breaks the chat. A 24-hour summary view feeds a nightly GitHub Actions job that runs the live scenario sweep, then fails (and emails the owner) when the slowest replies, backup use, rewritten answers or errors cross set limits.

### D63. A public status page instead of a dashboard app
The monitoring numbers are shown on a read-only Status page inside the site rather than in a separate dashboard tool: reply times, handoffs, rewritten answers, backup model use, errors, cost per conversation, a daily chart for the last week, the latest turns and the result of the nightly live check. The page shows totals and timings only, never who was in a conversation, and is cached and rate limited so it cannot load the database. Each nightly run also writes its results on its GitHub page.

### D64. A home page that works on phones and lets visitors try it in one tap
The home page explains the design in four steps (the model labels, code decides), shows an example conversation and the project's numbers, and turns each demo account into a card that opens the chat and sends its request. On phones the header, demo accounts and chat input were reworked so nothing wraps, squeezes or zooms. Filled gradients use a darker pair of colours so white text on them stays readable.

## Limitations

### L8. Refunds and tickets are not persisted
They live in memory with sessions (L12).

### L11. Customer routes have no auth
Anyone with the URL can chat. Routes are rate limited per session and per IP; real auth belongs to the product hosting the widget.

### L12. State lives in memory
Sessions, the refund ledger and tickets reset on restart, and only one backend instance can run. Each store sits behind a protocol (`SessionStore`, `RefundLedger`, `TicketStore`), so Postgres implementations can replace them without touching the agent.

### L13. Concurrent turns on one session
Two messages at once could race. `/api/chat` holds a lock per session for the whole turn (M2, M3); with several instances this would need a row lock.

### L35, L36. Unusual refund amounts
"Refund $-20" was read as $20, and "$0.004" rounded to $0.00 and failed as a tool error. Both are rejected before any rule runs.

### L37. Malformed citations
One answer cited `[refunds:8:0, account facts]`. `guardrails.normalize_citations` rewrites mixed brackets so the gate sees every id and the customer never sees a broken chip.

### L38. Impostor signals are heuristics
A patient impostor on a known network who asks politely is not held, and notices go to a simulated outbox. The production fix is proof of access: a one-time code to the email or phone on file.

### L43. Suspended-contract tickets name no charge
The agent stops at the contract check before looking up charges, so a person can resolve the ticket but not approve a refund from it.

### L46. One customer, two browsers
Each browser gets its own copy of the demo billing data, so two visitors' tickets for the same mock customer are decided against separate ledgers. In production there is one ledger.

## Fixes

### F5. Model names change
`gemini-flash-latest` and `gemini-2.5-flash` return 404 for this key. The working models are pinned in `config.py`, and each has a price in `agent/pricing.py` so the trace shows real cost.

### F6. The refund reason recorded the search query
The ticket's reason is now the customer's own words, capped at 280 characters, with email and card digits masked.

### F23. Identity details sent in two messages were forgotten
"5273" and then the email (or the other way round) got the request for both details every time, because the check needed both in one message and an email sent alone was never kept. Each half is now kept until the other arrives, and the reply asks only for the missing one.

### F24. "All of it" could not find the charge just shown
The amount question shows the charge date, and the live classifier copies that date back as the charge reference. The matcher accepted invoice ids, periods and month names but not dates, so the customer got "I couldn't match that". The charge date now matches.

### F25. Full card numbers were stored
A full card number typed into the chat reached the model and was kept in the chat history and the transcript the support team reads. It is now replaced with "card ending 1234" before anything reads or stores the message, and the reply asks the customer not to share full card numbers.

## Review findings

### B1. A refund must never be hidden by a busy model
A model outage after a refund once told the customer it had failed. Refund and escalation replies are fixed templates written by code, so they arrive even when both models are down.

### B2. A retrieval outage escalates instead of crashing
An embedding or database error now goes through the tool runner's retry and then escalates with a ticket.

### B3. Ending a voice call during the mic prompt
The mic stream granted after "End call" is stopped at once, and the token request is aborted.

### B4. A failed tool never shows a completed step
Steps emit `failed` when their tool fails twice, so the UI never ticks off a verification that did not happen.

### B5. Identity lockout
Three failed checks lock verification for the session, and failed checks are also counted per email across sessions (P16), so "New session" does not reset guessing.

### B6. Month names inside other words
"maybe" no longer matches the May charge. Month matching is whole-word only.

### M1. Refund status while a ticket is open
"Has my refund gone through?" reads the ledger even while a ticket is open; new refund actions stay blocked until a person decides.

### M2, M3. Per-visitor demo data and one turn at a time
Each browser gets its own copy of the demo billing data, kept across "New session", so the demo works for every visitor. A per-session lock stops a second tab or a voice request from overwriting a turn in progress.

## Proposals that were built

### P1, P16. Rate limits
Chat: 20 turns a minute per session and 60 per client IP. Voice: 10 sessions an hour per IP. Failed identity checks: 5 per email per 15 minutes across all sessions. Over the limit returns 429 with `Retry-After`.

### P3, P11. Two models, each the other's fallback
Flash-Lite labels messages and writes answers; 3.8 Flash is the fallback. Across three live sweeps 3.8 Flash answered only 11 of 40 calls before a 503 or 429; Flash-Lite answered in a median 0.9 s and passed every grounding check. Free-tier quota is per model, so one busy model rarely means both are.

### P10. Thinking level
`GEMINI_ANSWER_THINKING_LEVEL` can lower reasoning effort on the answer call. Off by default; one probe cut 7.1 s to 4.1 s, but the sample was too small to decide.

### P12. Voice audio on phones
The AudioContext is created and resumed inside the click, before any `await`, because Safari only starts audio inside a user gesture.

### P17. The ticket shows the problem
The ticket summary comes from the customer's first message about the issue plus the reason, not the last line of the chat.

### P18. Safe takeover
A takeover records who has the chat; taking it from a colleague needs `force: true` and is announced. A taken-over chat with no reply for a while returns to the AI with a notice.

### P21. AI pause switch
`POST /api/agent/settings` with `ai_paused` sends every new chat straight to a person without a redeploy.

### P25. Queue order
Open tickets sort by priority, then by who has waited longest.
