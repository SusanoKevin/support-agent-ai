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

### D65. When the model can't answer a money question safely, say who decides
If both of the model's drafts for a question about the customer's own money fail the promise or citation checks, the agent no longer gives up with a ticket. It says that a person on the Billing team decides every refund and offers to file the request once the customer names the charge. Other questions still go to a person after two failed drafts.

### D66. A backup model provider
When an NVIDIA key is configured, a busy, slow or confused Gemini call moves to NVIDIA NIM's Nemotron 3.5 Bolt, and the failed provider is skipped for a minute. Every guard and gate runs on the backup's output too.

### D67. Fixed replies in friendlier words
For a few safe replies (asking for identity details, a failed check, greetings), the model may reword the fixed text to fit the conversation. It never sees account data, and a deterministic check sends the fixed text instead if the rewording adds a number, a name, a claim, a promise or a hint about which detail was wrong.

### D68. A customer rating next to the safety numbers
"Did this solve it?" appears under the chat once the AI has answered. The status page shows the share of conversations solved without a person and not rated "no", and the share of customers who said it helped, beside how often the checks rewrote an answer. A bot can look successful by keeping people away from the team or by answering without checks; showing the three together makes either visible. Ratings are yes or no only, one per conversation.

### D69. A briefing on every ticket
Each ticket carries a briefing built in code: the problem in the customer's first words, why it was handed over, whether and as whom the customer was verified, what the agent checked, what it already told the customer, how often they pushed back and earlier tickets from the same chat. The person can answer without asking the customer to repeat anything. Contact details are masked.

### D70. Frustration goes to a person before the customer has to ask
The model labels a message as frustrated; code decides what that means. A second frustrated message about a question the AI is handling goes to a person at high priority. Refund, dispute and identity flows finish first, because they already end with a person and the evidence, and any ticket filed after a frustrated message is high priority.

### D71. Each reply records the exact policy text it cited
A grounded answer stores, with the reply, each section it cited and a hash of that section's text. If a policy document is edited later, the record still shows which wording the answer was based on.

### D72. Contact details never reach a model
Emails and phone numbers are swapped for placeholders before any prompt leaves the server, and code puts the real values back in what the model returns. The classifier copies the placeholder when it extracts an email, so identity checks work without the model seeing the address.

### D73. Simulated customers and a judge, every night
A model plays five customers (a refund request, an elderly customer, an angry customer, a prospect and an impostor) against the real agent, and a second call grades each conversation from 1 to 5 on policy fit, accuracy, language, coherence and relevance, and says whether the customer's goal was met. It is report only: the judge is a model too, so a low score is a reason to read the transcript, not a failed run.

### D74. Chasing a ticket gets a different answer the second time
The classifier labels a message that asks about progress on a request already with the team, in any wording ("any news?", "still nothing?", "can you hurry it up"), and is told whether a ticket is open, so "how long does this take?" only counts as chasing when there is something to chase. Code decides what happens: the first time, the customer gets the ticket's status; after that, a different reply saying the request is noted, and the ticket itself records how many times they asked. Neither reply gives a review time or promises anything.

### D75. The answer model never asks for account details
Whether a question needs the customer's account is decided in code, which sends the fixed identity request. A model draft that asks for an email address or card digits is rejected and rewritten, so a customer with a page that will not load is not asked for card details.

### D76. Voice asks for identity to be typed
Audio cannot be masked before the voice model hears it. When the agent needs the customer's email and card digits during a voice call, the voice assistant asks for them to be typed in the chat box instead, where they are masked like any chat message, and the chat box is brought up with the cursor in it. The call keeps running.

### D77. A customer who keeps waiting is brought to a person's attention
From the third time a customer asks about their open ticket, the chat is flagged as waiting in the handoff API and the support team view, and an alert goes to the team's webhook when one is configured. The alert carries ids only, never message text. A person can take over the chat, which clears the flag. The ticket's priority, status and team are not changed, and the customer is told the team knows they are waiting, with no time given.

### D78. The customer hears when a person picks up their request, and alerts are signed
The support team's tool can mark a ticket as picked up. The customer then sees, once, which person from which team is looking at their request and that the reply will come in this chat, never when or what it will be. A second person cannot pick up a ticket someone already has. Alerts to the team's webhook are signed with a shared secret over a timestamp and the exact body, so the receiver can reject forged or replayed requests; without a secret the webhook stays off.

### D79. The agent stays professional at all times
Every prompt that writes to customers asks for a courteous, calm tone, also when the customer is rude. Code enforces it: a model answer or rewording with slang, emoji, exclamation marks, swearing or talking down is rejected. An answer is rewritten once and then goes to a person; a rewording falls back to the fixed text. Every fixed reply is tested against the same check. Voice relies on its locked prompt, because its audio does not pass through the server.

### D80. When a customer keeps pushing, the agent calms things down
A frustrated customer first hears one short, sincere acknowledgement, in different words if they push again, and never a second apology on top of one already in the reply. The answer model is told the customer is upset and asked to acknowledge it first, say plainly what happens next, and never defend the company or repeat itself. Only the wording changes: code still decides when a person takes over.

### D81. Acknowledge the problem, not the customer's feelings
Research on service bots found that when a bot names a customer's emotions, customers rate it less competent. So the agent acknowledges the actual problem in one short sentence, then answers and gives the next step (see D84 for how that sentence is kept accurate). Phrases like "I understand how you feel" are rejected by the same check that keeps the tone professional.

### D84. The acknowledgement may only repeat what the customer said
The model used to copy an example sentence from its instructions, telling a customer "I'm sorry your refund hasn't arrived yet." when they had only asked how long refunds take. The examples are gone, and a check in code drops any opening apology or restatement that uses words the customer did not, so the reply never states a fact nobody gave. When it drops one, or the model writes none, an upset customer still gets a fixed calm line first. Lowering the temperature was tested and did not help: it makes answers repeatable, not accurate.

### D86. A larger backup model, and a second model that reviews answers
When Gemini is unavailable, NVIDIA's Nemotron Ultra answers and labels messages instead; it labelled messages far more accurately than the smaller model it replaces, at the cost of slower replies. The smaller model now reviews each answer after the code checks pass, looking for invented details, claims of actions the assistant cannot take, unsupported policy, off-topic answers and condescension. For now it only records its verdicts: it never changes or delays a reply, and whether it may ever block one will be decided from those records.

### D85. Answers may only state numbers, links and emails the model was given
Citing a policy section is not enough: the cited text must also contain the details. Every number, link and email in an answer has to appear in what the model was given (the customer's messages, their account facts or the policy excerpts). An answer with "3 business days" when the policy says 5 to 10 is rewritten once and then passed to a person. The same check exists in other open-source support agents.

### D82. Abuse is handled differently from frustration
Threats, slurs or name-calling aimed at the assistant or staff are labelled abusive; swearing about the problem is not. The first time, the agent sets a calm boundary and offers to keep helping. The second time it ends its part of the conversation, tags the ticket so the team can decide whether to reply, alerts the team's webhook with ids only, and stays silent until a person hands the chat back. There is no ban and no action on the account, and the abuse is never passed to a person unasked.

### D83. The team sees how the wait is going
A ticket's mood line used to be written once, when the ticket was filed. Now a frustrated message while the ticket is open adds a "while waiting" count to that ticket, next to the mood recorded at filing, so whoever picks it up knows the customer has grown impatient.

### D87. "What is a ticket number?" gets an answer
While a ticket is open, a customer who asks what a ticket is, or what the number is for, gets a fixed reply: a ticket is a request a person on the team looks at, the number is its reference, they need not do anything with it, and they can quote it if they contact us again. It includes their own ticket number. The question is matched in code before any other routing, because the classifier often gave it the open ticket's own label and the customer was told "This is already with our team" (L54). A question about how the ticket is going ("what's happening with my ticket?") is not matched and still gets the status.

### D88. The backup classifier must reply in the label schema
Requests to the NVIDIA backup's classifier carry the label schema as a structured-output setting, so the model has to return a valid label rather than free text. The reply is still validated, and anything unreadable counts as a busy model, so the chain moves on.

### D89. A second model checks tone before an upset customer gets an answer
The code tone check is a pattern match, so polite sarcasm passed it. When the classifier marks a message as frustrated, the answer waits for the reviewing model's verdict, for a few seconds at most. A "condescending" verdict sends the draft back like any failed check; a second one goes to a person. Every other verdict is only logged, because those checks are still being measured before they are allowed to block (D86). A busy or slow reviewer never holds the answer back, since the code checks already passed it, and the review is counted in the trace but not as a backup model or a rewrite.

### D90. Every answer check is counted
Each turn's monitoring row lists the reason for every draft a check sent back or trimmed, with no message text. The status page shows the counts per check for the last day and week, and the nightly sweep and simulated customers report them, so a check that starts firing much more after a prompt or model change shows up without anyone probing for it.

### D91. pass^k: right every time, not just once
`scripts/passk_eval.py` runs each case several times and reports pass^k, the chance that k runs in a row all pass, as in tau-bench. It covers the live scenarios whose outcome depends on a classifier label and a set of classifier probes for the labels that varied between runs (frustration, chasing a ticket, asking for a person, abuse, legal). It reports only and is run by hand, because each run uses free-tier quota.

### D92. The answer checker is Nemotron 3.5 Super VL
The first checker model became unavailable at NVIDIA. Of seven models scored on the same 37 labelled drafts, Super VL caught 20 of 21 bad drafts with no false alarms, recognised every condescending draft (the one verdict that can block, D89), and answered in under a second on its own quota, apart from the models that write the answers.

### D93. Voice never hears that the agent can refund
The voice model's speech goes from Gemini to the browser without passing the answer checks, so what is locked into its token matters. Its one tool now says the support agent files refund requests for the team to review, not that it issues refunds, and its prompt says to read the tool's reply as written and add nothing about refunds, accounts or tickets.

### D94. A locked-out customer gets the real wait and no promise
After too many failed identity checks the reply gives the lockout window in minutes, built from the same setting that enforces it, and no longer says the team will follow up by email. The window is a fixed rule, not a review time, so it does not break the no-timing rule.

### D95. A daily budget for all visitors together
Per-IP limits stop one visitor; they do not stop many. Chat turns and voice sessions also have a rolling 24-hour cap across everyone, checked after the per-IP limits so a refused message costs nothing. When it is used up the demo says it has reached today's limit. The client IP comes from a header Cloudflare overwrites in front of Render, checked with requests that each claimed a different IP.

### D96. A reloaded chat comes back
The session id survives a page reload, so the agent remembered a chat the widget showed as empty. The widget now loads the chat's transcript once and fills an empty chat with it, and the poll for new messages starts after it. The transcript never holds the reviewer's triage note. Because the session id is the only key, emails show as their first letter and domain, and card digits the customer typed show as dots.

### D97. A sleeping server, screen readers and starting over
The widget wakes the free server when it loads and explains the wait if nothing arrives within five seconds. A hidden live region reads each finished reply once, focus moves into the chat when it opens and back when it closes, Escape steps back and then closes, and on a phone the full-screen chat keeps keyboard focus inside it. Starting a new session asks once more when the chat has messages, and the button no longer sits next to Close.

### D98. Idle visitors are forgotten after a day
Sessions, transcripts, demo companies and per-session locks were kept until the server restarted, so memory and the cost of each save grew with every visitor since then. Each store now forgets entries with no activity for 24 hours, swept on writes at most once a minute, with no background task. A lock that is held is never dropped, so two turns on one chat can never overlap. Past the cap of 5,000 demo companies, the least recently used one goes first. The stores update their own dictionaries in place instead of copying them on every save; the records inside stay frozen, and the dictionaries never leave their class, so nothing else can see them change.

### D99. The app's database login cannot do damage
Every query already passes values as parameters, so there is no known SQL injection. Two guards cover a future mistake. CI fails on SQL built from strings (Ruff rule S608). And the app connects as `support_app`, a role that can read and add rows but cannot delete rows, change tables or read anything else in the database. Only the ingest script uses the owner login, and it also applies the schema, so the server never holds that login. The trade-off: a schema change is a manual step, run before deploying.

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

### L54. Everyday words while a ticket is open
"What is a ticket number?" was answered with "This is already with our team". Fixed by D87.

### L51. Voice audio is not masked
The browser talks to Gemini Live directly (D3), so an email spoken aloud reaches the Live model. The voice assistant asks for identity to be typed instead (D76), but a customer can still say it unprompted. The chat turns that voice triggers are masked like any other (D72); masking the audio itself would need a server relay.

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

### D100. A cheaper rate limiter and a per-IP cap on updates
A limiter call trims only the key it touches and sweeps all keys once a window, so its cost no longer grows with the number of clients. `/api/sessions/{id}/updates` is capped at 240 a minute per IP as well as 90 per session, so new session ids do not get round the limit.

### D101. The team view reads only the visitor's own chats
The transcript store indexes sessions by workspace. Before, the list took the 1,000 newest chats of every visitor and then filtered, so on a busy day a visitor's own chats could fall outside it.

### D102. Security headers
The website sends a Content-Security-Policy, `X-Frame-Options: DENY`, `nosniff`, a referrer policy and a permissions policy that allows only the microphone; the API sends `nosniff`. The policy is static with `'unsafe-inline'`: nonces would render every page on request, and the site renders no user-supplied HTML.

### D103. Agent names are letters
`X-Agent-Name` accepts letters, spaces and `.'-`, up to 60 characters, because customers see it and a helpdesk might render it as HTML. The API still trusts the name, as it trusts the token: the calling tool must send its own signed-in user.

### D104. API docs can be switched off
`API_DOCS` (default true) serves `/docs`, `/redoc` and `/openapi.json`. They stay on for this portfolio demo; a production deployment would set it to false.

### D105. Identity check limits
Email plus the last 4 card digits is a weak factor: 10,000 combinations, and the lockout that stops guessing also lets anyone who knows an email keep that customer locked out. Production would send a one-time code to the email on file, and count lockouts per email and source IP together.

### D106. Pointers to the team view and trace
After the first finished reply and the first ticket, a one-time chip under the reply opens the trace or the team view. Wider screens also show text labels on those two buttons.

### D107. The team view refreshes itself
While open, it reads the ticket list every 5 seconds.

### D108. Customers without a card
The identity request says that someone who does not pay by card can say so, and that the refund rules can be asked about without signing in. The classifier labels `no_card`; code files a Billing ticket without any identity check. These two sentences are never reworded by the model.

### D109. Voice says up front that details are typed
The voice panel says, before a call, that email and card digits are typed in the chat (D76).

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

### P35. Structured output for the backup classifier
Built as D88.

### P36. A model review of tone for upset customers
Built as D89.

### P37. The sweep's promise check ignores denials
The live sweep's check for promised outcomes skips a match that follows "whether" or "if", so the fixed reply "I can't say whether you'll get a refund" is no longer counted as a promise.

### P38. Count every check's blocks
Built as D90.
