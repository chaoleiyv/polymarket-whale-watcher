"""Twitter search service for whale trade verification."""

import logging
import os
from typing import Literal, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)


# ---------- Retry-enabled HTTP GET ----------
_shared_session: Optional[requests.Session] = None


def robust_get(url: str, **kwargs) -> requests.Response:
    """GET request with automatic retry (3 retries, exponential backoff)."""
    global _shared_session
    if _shared_session is None:
        _shared_session = requests.Session()
        retry = Retry(
            total=3,
            backoff_factor=0.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=["GET"],
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        _shared_session.mount("http://", adapter)
        _shared_session.mount("https://", adapter)
    kwargs.setdefault("timeout", 15)
    return _shared_session.get(url, **kwargs)


SEARCH_ENDPOINTS = {
    "twitterapi.io": "https://api.twitterapi.io/twitter/tweet/advanced_search",
    "blipbird": "https://api.blipbird.com/twitter/tweet/advanced_search",
}


def _parse_tweet_text(tweet_data: dict) -> Optional[dict]:
    """Parse and format a single tweet."""
    try:
        # API returns author (not user), with userName (not username)
        author = tweet_data.get("author") or tweet_data.get("user") or {}
        user = author.get("userName") or author.get("username") or "unknown"
        text = tweet_data.get("text", "")
        if not isinstance(text, str):
            return None
        likes = tweet_data.get("likeCount") or tweet_data.get("favorite_count") or 0
        retweets = tweet_data.get("retweetCount") or tweet_data.get("retweet_count") or 0
        created_at = tweet_data.get("createdAt") or tweet_data.get("created_at") or ""
        engagement = int(likes) + int(retweets)
        return {
            "user": user,
            "text": text,
            "engagement": engagement,
            "time": created_at,
        }
    except Exception:
        return None


def _format_tweets_report(title: str, parsed_tweets: list[dict], total_engagement: int) -> str:
    """Format tweets list as a report."""
    report = [f"--- {title} ---"]
    report.append(f"Total Engagement in Sample: {total_engagement} (Likes+RTs)")
    report.append("Top Discussions:")
    for idx, item in enumerate(parsed_tweets):
        text_preview = item["text"][:200]
        if len(item["text"]) > 200:
            text_preview += "..."
        report.append(f'{idx + 1}. @{item["user"]} (🔥{item["engagement"]}): "{text_preview}"')
    report.append("-------------------------------------------")
    return "\n".join(report)


class _SearchError(Exception):
    def __init__(self, reason: str, status: Optional[int] = None):
        super().__init__(f"Twitter search unavailable: {reason}")
        self.status = status


class TwitterSearchService:
    """
    Twitter search service for whale trade verification.

    Uses Twitter API for social sentiment search.
    """

    def __init__(self, api_key: Optional[str] = None):
        """The existing api_key argument belongs only to the legacy host."""
        self.provider = os.getenv("TWITTER_SEARCH_PROVIDER", "twitterapi.io").strip().lower()
        if self.provider == "blipbird":
            field = "BLIPBIRD_API_KEY"
            self.api_key = os.getenv(field, "").strip()
        elif self.provider == "twitterapi.io":
            field = "TWITTER_API_KEY"
            self.api_key = (api_key or os.getenv(field, "")).strip()
        else:
            self.api_key = ""
            self.disabled_reason = "unknown TWITTER_SEARCH_PROVIDER"
            return
        self.disabled_reason = f"{field} not configured"

    def _get_headers(self) -> dict[str, str]:
        """Get request headers with API key."""
        return {"X-API-Key": self.api_key}

    def is_available(self) -> bool:
        """Check if Twitter search is available (API key is set)."""
        return bool(self.api_key and self.api_key.strip().upper() != "NONE")

    def search_tweets(
        self,
        query: str,
        search_mode: Literal["top", "latest"] = "top",
        limit: int = 10,
    ) -> str:
        """
        Search Twitter for tweets matching a query.

        Args:
            query: Search query (e.g., "Trump", "Bitcoin", "Fed rate")
            search_mode: "top" for most relevant, "latest" for most recent
            limit: Number of tweets to return (1-20)

        Returns:
            Formatted report of tweets with engagement metrics.
        """
        if not self.is_available():
            return f"Twitter search unavailable: {self.disabled_reason}"

        try:
            report = self._search(query, search_mode, limit)
        except _SearchError as exc:
            return str(exc)
        return report or f"No recent tweets found for '{query}'."

    def _search(self, query: str, search_mode: str, limit: int) -> Optional[str]:
        """Return None only for a successful empty page."""
        limit = max(1, min(limit, 20))
        query_type = "Top" if search_mode == "top" else "Latest"

        params = {"query": query, "queryType": query_type}
        # Blipbird returns a page. Bound the reported sample locally.
        if self.provider == "twitterapi.io":
            params["limit"] = str(limit)

        try:
            response = robust_get(
                SEARCH_ENDPOINTS[self.provider],
                params=params,
                headers=self._get_headers(),
                timeout=15,
                allow_redirects=False,
            )
            if response.status_code == 410 and self.provider == "twitterapi.io":
                raise _SearchError(
                    "TwitterAPI.io shut down (HTTP 410). "
                    "Set TWITTER_SEARCH_PROVIDER=blipbird and BLIPBIRD_API_KEY to resume.",
                    status=410,
                )
            if response.status_code != 200:
                raise _SearchError(f"HTTP {response.status_code}", response.status_code)

            data = response.json()
            if not isinstance(data, dict) or data.get("status") == "error":
                raise _SearchError("provider error")
            tweets_raw = data.get("tweets")
            if not isinstance(tweets_raw, list):
                raise _SearchError("invalid response")
            if not tweets_raw:
                return None

            # Parse tweets
            parsed_tweets = []
            total_engagement = 0

            for t in tweets_raw[:limit]:
                p = _parse_tweet_text(t)
                if p:
                    parsed_tweets.append(p)
                    total_engagement += p["engagement"]

            if not parsed_tweets:
                raise _SearchError("invalid tweet data")
            mode_label = "Hot" if search_mode == "top" else "Latest"
            return _format_tweets_report(
                f"Twitter Search Results for '{query}' [{mode_label}]",
                parsed_tweets,
                total_engagement,
            )

        except (requests.RequestException, ValueError) as exc:
            logger.warning("Twitter search failed (%s)", type(exc).__name__)
            raise _SearchError("request or response error") from exc

    def search_for_market(
        self,
        market_question: str,
        limit: int = 10,
    ) -> str:
        """
        Search Twitter for information relevant to a prediction market.

        Combines both TOP (importance/engagement) and LATEST (timeliness) results
        to balance relevance and recency.

        Args:
            market_question: The market question to search for
            limit: Number of tweets per search mode (will search both top and latest)

        Returns:
            Combined search results from both search modes.
        """
        if not self.is_available():
            return f"Twitter search unavailable: {self.disabled_reason}"

        results = []
        failure = None
        query = market_question[:100]
        for mode, label in (
            ("top", "Hot Tweets (High Engagement / Importance)"),
            ("latest", "Latest Tweets (Real-Time / Timeliness)"),
        ):
            try:
                report = self._search(query, mode, limit)
            except _SearchError as exc:
                failure = str(exc)
                if exc.status in (401, 402, 403, 410):
                    break
                continue
            if report:
                results.append(f"## {label}\n{report}")

        if results:
            return "\n\n".join(results)
        return failure or f"No relevant tweets found for: {market_question[:50]}..."


# Singleton instance
_twitter_service: Optional[TwitterSearchService] = None


def get_twitter_service() -> TwitterSearchService:
    """Get the singleton Twitter search service instance."""
    global _twitter_service
    if _twitter_service is None:
        _twitter_service = TwitterSearchService()
    return _twitter_service
