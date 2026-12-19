from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import database
import kmScore as km
import query_parser
import scoring
from conftest import FakeFAISS

STATS = {
    "mean": {"active_users": 100, "revenue": 1000, "ueh_proxy": 1, "payback_proxy": 10, "capeff_proxy": 1},
    "std": {"active_users": 10, "revenue": 100, "ueh_proxy": 1, "payback_proxy": 5, "capeff_proxy": 1},
}


def meta(**kw):
    m = {"stage": "Seed", "industry": "SaaS",
         "key_metrics": {"mrr_inr": 1000, "active_users": 100, "cac_inr": 100},
         "funding_ask": {"amount_inr": 12000}}
    m.update(kw)
    return m


# ---- kmScore ----
def test_kmscore_average_startup_is_about_50():
    # revenue/users=10, ueh=0.1, payback=10 (=mean), capeff=1 (=mean); only ueh z=-0.9
    s = km.kmScore(meta(), STATS).score()
    assert s == round(50 + 10 * (-0.9 * 0.3), 2)


def test_kmscore_unknown_stage_and_empty_stats_return_zero():
    assert km.kmScore(meta(stage="Nope"), STATS).score() == 0
    assert km.kmScore(meta(), {}).score() == 0


def test_kmscore_clamped_to_0_100():
    hi = meta(key_metrics={"mrr_inr": 10**9, "active_users": 10**6, "cac_inr": 1})
    assert km.kmScore(hi, STATS).score() == 100
    stats = {"mean": dict(STATS["mean"], revenue=10**9), "std": dict(STATS["std"], revenue=1)}
    lo = meta(stage="Series B", key_metrics={})
    assert 0 <= km.kmScore(lo, stats).score() <= 100


def test_kmscore_revenue_field_depends_on_industry():
    km_ = {"mrr_inr": 5000, "monthly_revenue_inr": 100, "active_users": 100, "cac_inr": 100}
    saas = km.kmScore(meta(key_metrics=km_, industry="SaaS"), STATS).score()
    fin = km.kmScore(meta(key_metrics=km_, industry="Fintech"), STATS).score()
    assert saas > fin


def test_kmscore_zero_std_does_not_divide_by_zero():
    stats = {"mean": STATS["mean"], "std": {k: 0 for k in STATS["std"]}}
    assert km.kmScore(meta(), stats).score() == 50


# ---- manual_parse_query ----
def test_manual_parse_query():
    c = query_parser.startups_collection
    c.distinct.side_effect = lambda f: {"industry": ["SaaS", "AI"], "startup_stage": ["Seed"], "region": ["India"]}[f]
    r = query_parser.manual_parse_query("SaaS startups in India seed payments")
    assert r == {"primary_industry": "SaaS", "stage_preferences": ["Seed"],
                 "regions_preferred": ["India"], "text_search": "payments"}


def test_manual_parse_query_no_match_gives_none():
    c = query_parser.startups_collection
    c.distinct.side_effect = lambda f: []
    assert query_parser.manual_parse_query("hello")["primary_industry"] == "None"


# ---- parse_query ----
def test_parse_query_plain_json():
    with patch.object(query_parser, "chain") as ch:
        ch.invoke.return_value = '{"primary_industry":"AI","stage_preferences":[],"regions_preferred":[],"text_search":"x"}'
        assert query_parser.parse_query("q")["primary_industry"] == "AI"


def test_parse_query_strips_code_fence():
    with patch.object(query_parser, "chain") as ch:
        ch.invoke.return_value = '```json\n{"primary_industry":"AI"}\n```'
        assert query_parser.parse_query("q") == {"primary_industry": "AI"}


def test_parse_query_falls_back_to_manual_on_bad_output():
    with patch.object(query_parser, "chain") as ch, patch.object(query_parser, "manual_parse_query", return_value={"m": 1}):
        ch.invoke.return_value = "not json"
        assert query_parser.parse_query("q") == {"m": 1}


# ---- cache (real module, fake redis) ----
def test_cache_hit_and_miss():
    import sys
    import types
    sys.modules.pop("cache", None)
    fake = MagicMock()
    with patch("redis.Redis", return_value=fake):
        import cache
    fake.get.return_value = '{"a": 1}'
    assert cache.get_parsed_query("k") == {"a": 1}
    fake.get.return_value = None
    sys.modules["query_parser"] = types.SimpleNamespace(parse_query=lambda k: {"b": 2})
    try:
        assert cache.get_parsed_query("k") == {"b": 2}
        fake.set.assert_called_once_with("parsed_query:k", '{"b": 2}', ex=3600)
    finally:
        sys.modules["query_parser"] = query_parser


# ---- score_startups ----
def startup(name, stage="Seed", **kw):
    d = {"startup_name": name, "startup_stage": stage, "industry": "SaaS", "region": "India",
         "key_metrics": {"mrr_inr": 1000, "active_users": 100, "cac_inr": 100},
         "funding_ask": {"amount_inr": 12000}}
    d.update(kw)
    return d


def test_score_startups_ranks_by_blend_of_semantic_and_metrics():
    database.stage_statistics_collection.find.return_value = [{"stage": "Seed", **STATS}]
    FakeFAISS.distances = [0.5, 0.1]  # B is semantically closer
    out = scoring.score_startups("inv", [startup("A"), startup("B")])
    assert [o["startup_name"] for o in out] == ["B", "A"]
    km_score = km.kmScore(meta(), STATS).score()
    assert out[0]["score"] == round(0.7 * 90 + 0.3 * km_score, 2)
    assert set(out[0]) == {"startup_name", "score", "industry", "stage", "region", "tagline", "website"}


def test_score_startups_missing_stage_stats_uses_zero_metric_score():
    database.stage_statistics_collection.find.return_value = []
    FakeFAISS.distances = [0.2]
    out = scoring.score_startups("inv", [startup("A")])
    assert out[0]["score"] == round(0.7 * 80, 2)


def test_score_startups_clamps_semantic_score():
    database.stage_statistics_collection.find.return_value = []
    FakeFAISS.distances = [5.0, -3.0]
    out = scoring.score_startups("inv", [startup("A"), startup("B")])
    assert [o["score"] for o in out] == [70.0, 0.0]


# ---- /search endpoint ----
@pytest.fixture
def client():
    import main
    return TestClient(main.app), main


BODY = {"keyword": "ai", "stage_preferences": [], "sector_focus": [], "regions_preferred": []}


def test_search_validation_422(client):
    c, _ = client
    assert c.post("/search", json={"keyword": "x"}).status_code == 422


def test_search_empty_results(client):
    c, m = client
    parsed = {"primary_industry": "None", "text_search": "ai"}
    with patch.object(m, "get_parsed_query", return_value=parsed), patch.object(m, "search_startups", return_value=[]):
        r = c.post("/search", json=BODY)
    assert r.status_code == 200 and r.json() == []


def test_search_filters_request_overrides_parsed(client):
    c, m = client
    parsed = {"primary_industry": "AI", "stage_preferences": ["Seed"], "regions_preferred": ["USA"], "text_search": "t"}
    body = dict(BODY, sector_focus=["SaaS"], regions_preferred=["India"])
    with patch.object(m, "get_parsed_query", return_value=parsed), \
         patch.object(m, "search_startups", return_value=[]) as ss:
        c.post("/search", json=body)
    ss.assert_called_once_with(industry_filter=["SaaS"], text_query="t",
                               stage_preferences=["Seed"], regions_preferred=["India"])


def test_search_uses_parsed_industry_and_returns_scored(client):
    c, m = client
    parsed = {"primary_industry": "AI", "text_search": "t"}
    with patch.object(m, "get_parsed_query", return_value=parsed), \
         patch.object(m, "search_startups", return_value=[{"x": 1}]) as ss, \
         patch.object(m, "score_startups", return_value=[{"startup_name": "A"}]):
        r = c.post("/search", json=BODY)
    assert r.json() == [{"startup_name": "A"}]
    assert ss.call_args.kwargs["industry_filter"] == ["AI"]


def test_search_missing_primary_industry_means_no_filter(client):
    c, m = client
    with patch.object(m, "get_parsed_query", return_value={"text_search": "t"}), \
         patch.object(m, "search_startups", return_value=[]) as ss:
        r = c.post("/search", json=BODY)
    assert r.status_code == 200 and ss.call_args.kwargs["industry_filter"] == []


def test_search_without_investor_id_fails_clearly(client):
    c, m = client
    with patch.object(m, "INVESTOR_ID", None):
        r = c.post("/search", json=BODY)
    assert r.status_code == 500 and "INVESTOR_ID" in r.json()["detail"]


def test_langchain_debug_off_by_default():
    import langchain
    assert langchain.debug is False


# ---- database.search_startups (real, mocked collection) ----
def test_database_search_startups_builds_query():
    import importlib, sys
    sys.modules.pop("database", None)
    with patch("pymongo.MongoClient"):
        import database as real
    real.startups_collection = MagicMock()
    real.startups_collection.find.return_value = []
    real.search_startups(["AI"], " hi ", ["Seed"], ["India"])
    q = real.startups_collection.find.call_args.args[0]
    assert q == {"industry": {"$in": ["AI"]}, "startup_stage": {"$in": ["Seed"]},
                 "region": {"$in": ["India"]}, "$text": {"$search": " hi "}}
    real.search_startups(text_query="   ")
    assert real.startups_collection.find.call_args.args[0] == {}
    sys.modules["database"] = database
