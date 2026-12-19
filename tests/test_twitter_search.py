"""Network-free tests for the market sentiment tool."""

from unittest.mock import Mock

import pytest
import requests

from src.services import twitter_search as search


def reply(status=200, **body):
    response = Mock(status_code=status, text="")
    response.json.return_value = body
    return response


@pytest.fixture
def get(monkeypatch):
    monkeypatch.setenv("TWITTER_SEARCH_PROVIDER", "blipbird")
    monkeypatch.setenv("TWITTER_API_KEY", "legacy")
    monkeypatch.setenv("BLIPBIRD_API_KEY", "new")
    mock = Mock(return_value=reply(tweets=[]))
    monkeypatch.setattr(search, "robust_get", mock)
    return mock


def test_410_is_not_reported_as_no_discussion(get, monkeypatch):
    monkeypatch.delenv("TWITTER_SEARCH_PROVIDER")
    get.return_value = reply(410, code="service_discontinued")
    result = search.TwitterSearchService().search_for_market("Market")
    assert "unavailable" in result and "410" in result
    assert "No relevant tweets" not in result
    get.assert_called_once()
    assert get.call_args.args[0] == "https://api.twitterapi.io/twitter/tweet/advanced_search"
    assert get.call_args.kwargs["headers"]["X-API-Key"] == "legacy"


def test_top_and_latest_use_selected_key_and_enforce_local_limit(get):
    tweet = {"author": {"userName": "alice"}, "text": "Error reports", "likeCount": 2}
    get.return_value = reply(tweets=[tweet, {"text": "extra", "likeCount": 9}])
    result = search.TwitterSearchService(api_key="old-explicit").search_for_market("X", limit=1)
    assert result.count("@alice") == 2
    assert "extra" not in result
    assert result.count("Total Engagement in Sample: 2 ") == 2
    assert get.call_count == 2
    for call, mode in zip(get.call_args_list, ("Top", "Latest")):
        assert call.args[0] == "https://api.blipbird.com/twitter/tweet/advanced_search"
        assert call.kwargs["params"] == {"query": "X", "queryType": mode}
        assert call.kwargs["headers"] == {"X-API-Key": "new"}
        assert call.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("key", ["", "  ", "NONE"])
def test_other_credentials_cannot_enable_selected_service(get, monkeypatch, key):
    monkeypatch.setenv("BLIPBIRD_API_KEY", key)
    service = search.TwitterSearchService(api_key="old-explicit")
    assert not service.is_available()
    assert "BLIPBIRD_API_KEY" in service.search_tweets("X")
    get.assert_not_called()


def test_unknown_provider_disables_optional_search(get, monkeypatch):
    monkeypatch.setenv("TWITTER_SEARCH_PROVIDER", "other")
    service = search.TwitterSearchService()
    assert not service.is_available()
    assert "TWITTER_SEARCH_PROVIDER" in service.search_for_market("Market")
    get.assert_not_called()


def test_real_empty_result_is_preserved(get):
    result = search.TwitterSearchService().search_for_market("Market")
    assert "No relevant tweets found" in result
    assert get.call_count == 2


@pytest.mark.parametrize(
    "response", [reply(status=200, tweets=None), reply(200, message="bad"), reply(402)]
)
def test_failed_queries_are_never_a_zero_signal(get, response):
    get.return_value = response
    result = search.TwitterSearchService().search_for_market("Market")
    assert "unavailable" in result
    assert "No relevant tweets" not in result


def test_api_error_with_empty_tweets_is_not_a_valid_empty_page(get):
    get.return_value.json.return_value = {"status": "error", "tweets": []}
    assert "unavailable" in search.TwitterSearchService().search_for_market("X")


def test_partial_failure_keeps_successful_results(get):
    get.side_effect = [requests.Timeout(), reply(tweets=[{"text": "a result"}])]
    result = search.TwitterSearchService().search_for_market("Market")
    assert "a result" in result and "Latest Tweets" in result
    assert "Hot Tweets" not in result


def test_malformed_tweet_is_not_reported_as_no_matches(get):
    get.return_value = reply(tweets=[{"text": None}])
    assert "unavailable" in search.TwitterSearchService().search_for_market("Market")


def test_the_existing_market_tool_still_uses_the_selected_host(get):
    from src.services.tools import ToolRegistry

    registry = ToolRegistry(twitter_api_key="legacy", tavily_api_key="")
    assert "No relevant tweets" in registry.call("search_twitter", query="Market")
    assert get.call_args.kwargs["headers"] == {"X-API-Key": "new"}
