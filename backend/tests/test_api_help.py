"""The help center the AI links to: the same policy files the knowledge base is built from (log D45)."""

from app.help import load_help, slugify
from app.main import create_app
from tests.test_api_agent import _call
from tests.test_orchestrator import make_deps


def test_slug_matches_the_frontend_rule():  # frontend/lib/citations.ts helpSlug
    assert slugify("Refund eligibility window") == "refund-eligibility-window"
    assert slugify("API rate limit errors") == "api-rate-limit-errors"
    assert slugify("  Who can request a refund?  ") == "who-can-request-a-refund"


def test_every_policy_doc_becomes_an_article_with_one_section_per_rule():
    articles = {a.doc: a for a in load_help()}
    assert set(articles) == {"escalation", "glossary", "plans", "refunds", "troubleshooting"}
    refunds = articles["refunds"]
    assert refunds.title == "Refund Policy"
    assert refunds.sections[0].slug == "refund-eligibility-window"
    assert all("Tiers:" not in s.text for s in refunds.sections)
    assert refunds.sections[1].tiers == ("pro",)


async def test_help_routes_list_and_serve_articles():
    app = create_app(deps=make_deps())
    index = (await _call(app, "GET", "/api/help")).json()["articles"]
    assert {a["doc"] for a in index} == {"escalation", "glossary", "plans", "refunds", "troubleshooting"}
    article = (await _call(app, "GET", "/api/help/refunds")).json()
    assert article["sections"][0]["heading"] == "Refund eligibility window"
    assert (await _call(app, "GET", "/api/help/nope")).status_code == 404
