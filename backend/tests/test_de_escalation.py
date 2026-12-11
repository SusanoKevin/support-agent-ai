"""When a customer keeps pushing, the agent eases the situation instead of heating it up (log D80). User: "if the
customer keeps pushing it should try it's best to ease and calm the situation not escalate it further".

A frustrated message gets one calm line of acknowledgement before the fixed reply, worded differently when they
push again, never doubled when the reply already apologises. The answer model is told the customer is upset and
asked to acknowledge it first. Code still decides what happens; this only changes how it is said."""

from app.agent import templates
from app.agent.guardrails import tone_gate
from tests.test_orchestrator import ANSWER, C, make_deps, text, turn

CHASE = dict(asks_ticket_status=True)


async def test_a_frustrated_chase_is_acknowledged_before_the_status():
    deps = make_deps(C("wants_human"), C("other", frustrated=True, **CHASE))
    await turn(deps, message="person please")
    reply = text(await turn(deps, message="where is everyone, this is ridiculous"))
    assert reply.startswith(templates.CALM_FIRST)
    assert "nothing has been decided yet" in reply.lower()


async def test_pushing_again_gets_a_different_acknowledgement_not_the_same_words():
    deps = make_deps(C("wants_human"), C("other", frustrated=True, **CHASE), C("other", frustrated=True, **CHASE))
    await turn(deps, message="person please")
    first = text(await turn(deps, message="this is ridiculous"))
    second = text(await turn(deps, message="still nothing?? unbelievable"))
    assert first.startswith(templates.CALM_FIRST) and second.startswith(templates.CALM_AGAIN)


async def test_a_calm_customer_gets_no_acknowledgement_line():
    deps = make_deps(C("wants_human"), C("other", **CHASE))
    await turn(deps, message="person please")
    reply = text(await turn(deps, message="any news?"))
    assert templates.CALM_FIRST not in reply and templates.CALM_AGAIN not in reply


async def test_a_reply_that_already_apologises_is_not_doubled():
    deps = make_deps(C("policy_question", frustrated=True), C("policy_question", frustrated=True))
    await turn(deps, message="this is so annoying")
    reply = text(await turn(deps, message="still not working, ridiculous"))  # goes to a person (log D70)
    assert reply.lower().count("sorry") == 1


async def test_the_answer_model_is_told_the_customer_is_upset():
    deps = make_deps(C("policy_question", frustrated=True))
    assert text(await turn(deps, message="your billing page is useless")) == f"{templates.CALM_FIRST} {ANSWER}"
    assert "upset" in deps.llm.prompts[-1]


async def test_a_calm_question_has_no_upset_note():
    deps = make_deps(C("policy_question"))
    await turn(deps, message="how do refunds work")
    assert "upset" not in deps.llm.prompts[-1]


def test_chasing_again_does_not_sound_like_a_rebuke():
    for refund in (True, False):
        assert "asked before" not in templates.ticket_status_again("tk_1", refund).lower()


def test_prompts_ask_the_model_to_calm_things_down():
    for prompt in (templates.RESPOND_SYSTEM, templates.VOICE_SYSTEM_PROMPT):
        assert "acknowledge" in prompt.lower(), prompt[:60]


# P32 (log D81): acknowledge the trouble, not the feeling. Research: a bot naming a customer's emotions is rated less
# competent (USF 2026, MIS Quarterly); solution-first replies read as more competent.
NAMES_FEELINGS = ("I understand this is very frustrating for you.", "I understand how you feel.",
                  "I can see you're frustrated.", "I can imagine how upsetting this must be.",
                  "I understand your frustration.")


def test_answers_that_name_the_customers_feelings_are_blocked():
    for answer in NAMES_FEELINGS:
        assert not tone_gate(f"{answer} Refunds go back to your card [refunds:1:0].").passed, answer


def test_acknowledging_the_trouble_passes():
    assert tone_gate("I'm sorry about the trouble with the billing page. Try a private window [troubleshooting:3:0].").passed


def test_calm_lines_acknowledge_the_trouble_not_the_feeling():
    for line in (templates.CALM_FIRST, templates.CALM_AGAIN, templates.ESCALATION_LEAD["customer_frustrated"]):
        assert "frustrat" not in line.lower() and "feel" not in line.lower(), line


def test_prompts_ask_to_acknowledge_the_problem_and_go_to_the_next_step():
    for prompt in (templates.RESPOND_SYSTEM, templates.VOICE_SYSTEM_PROMPT,
                   templates.answer_prompt("x", "", None, {}, "", upset=1)):
        assert "not their feelings" in prompt, prompt[:60]


# D84: the model may acknowledge the problem only in the customer's own terms. An opening apology that adds a
# detail they never gave ("your refund hasn't arrived") is a made-up fact, so code drops it and the fixed calm
# line is used instead. Found live: the model copied a prompt example word for word onto an unrelated question.
from app.agent.guardrails import drop_invented_ack  # noqa: E402

ASKED = "this is ridiculous, I've been charged and still can't find how long refunds take to come back"
BODY = "Refunds take 5 to 10 business days [refunds:1:0]."


def test_an_apology_that_adds_a_detail_the_customer_never_gave_is_dropped():
    assert drop_invented_ack(f"I am sorry your refund hasn't arrived yet. {BODY}", ASKED) == BODY


def test_an_apology_in_the_customers_own_terms_is_kept():
    answer = f"I'm sorry you still can't find how long refunds take. {BODY}"
    assert drop_invented_ack(answer, ASKED) == answer


def test_a_plain_apology_with_no_details_is_kept():
    answer = f"I'm sorry about the trouble with this. {BODY}"
    assert drop_invented_ack(answer, ASKED) == answer


def test_an_answer_without_an_apology_is_untouched():
    assert drop_invented_ack(BODY, ASKED) == BODY


async def test_an_invented_acknowledgement_is_replaced_by_the_calm_line():
    invented = f"I'm sorry your refund hasn't arrived yet. {ANSWER}"
    deps = make_deps(C("policy_question", frustrated=True), answers=[invented])
    reply = text(await turn(deps, message=ASKED))
    assert reply.startswith(templates.CALM_FIRST)
    assert "arrived" not in reply


def test_the_prompt_has_no_example_sentences_to_copy():
    assert "for example \"I'm sorry" not in templates.RESPOND_SYSTEM
    assert "only what they told you" in templates.RESPOND_SYSTEM


# Live, the new prompt made the model restate instead of apologise ("I understand you were charged and are waiting
# for a refund"), which can add details too. An uncited opening restatement gets the same check.
def test_a_restatement_that_adds_a_detail_is_dropped():
    assert drop_invented_ack(f"I understand you were charged and are waiting for a refund. {BODY}", ASKED) == BODY


def test_an_accurate_restatement_is_kept():
    answer = f"I understand you want to know how long refunds take. {BODY}"
    assert drop_invented_ack(answer, ASKED) == answer


def test_a_cited_opening_sentence_is_policy_not_an_acknowledgement():
    answer = "Refunds arrive within 5 to 10 business days [refunds:1:0]. Your bank may take longer."
    assert drop_invented_ack(answer, ASKED) == answer


def test_restatements_in_slightly_different_grammar_are_kept():
    cases = [("Your billing page will not load again.", "your billing page won't load AGAIN, what am I supposed to do"),
             ("You are asking about a refund after thirty days.", "can I even get a refund after 30 days or not"),
             ("You cannot log in after resetting your password three times.", "why can't I log in, I reset my password 3 times"),
             ("I understand you are having trouble finding your invoices.", "where do I even find my invoices")]
    for opening, message in cases:
        answer = f"{opening} {BODY}"
        assert drop_invented_ack(answer, message) == answer, opening


def test_past_tense_helpers_are_not_new_details():
    # Found on the NIM backup model: an exact restatement was dropped over "were".
    answer = f"You were charged and still cannot find how long refunds take to come back. {BODY}"
    assert drop_invented_ack(answer, ASKED) == answer


def test_an_invented_cause_is_still_a_new_detail():
    # Also NIM: "because" adds a cause the customer never gave.
    answer = f"You cannot log in because you reset your password three times. {BODY}"
    assert drop_invented_ack(answer, "wtf why can't I log in, I reset my password 3 times") == BODY
