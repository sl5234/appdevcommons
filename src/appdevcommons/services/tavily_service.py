"""Tavily web search service."""

from typing import Any

from tavily import TavilyClient


class TavilyService:
    """Web search and content extraction using the Tavily API."""

    @staticmethod
    def search(
        query: str,
        tavily_client: TavilyClient,
        search_depth: str = "basic",
        max_results: int = 5,
    ) -> dict[str, Any]:
        """
        Execute a web search using the Tavily API.

        Args:
            query: The search query string.
            tavily_client: The Tavily client instance.
            search_depth: Search depth - "basic" or "advanced".
            max_results: Maximum number of results to return.

        Returns:
            dict: Raw Tavily response dict containing search results.

        Example:
            >>> from tavily import TavilyClient
            >>> client = TavilyClient(api_key="...")
            >>> results = TavilyService.search("latest AI news", client)
        """
        response = tavily_client.search(
            query=query,
            search_depth=search_depth,
            max_results=max_results,
        )
        return dict(response)

    @staticmethod
    def extract(url: str, tavily_client: TavilyClient) -> str:
        """
        Extract the full content of a webpage by URL.

        Args:
            url: The URL to extract content from.
            tavily_client: The Tavily client instance.

        Returns:
            str: Raw markdown content of the page.

        Raises:
            RuntimeError: If Tavily could not extract content from the URL.

        Example:
            >>> from tavily import TavilyClient
            >>> client = TavilyClient(api_key="...")
            >>> content = TavilyService.extract("https://example.com", client)
        """
        response = tavily_client.extract(urls=url, format="markdown")
        if not response["results"]:
            failed = response.get("failed_results", [])
            reason = failed[0].get("error", "unknown error") if failed else "unknown error"
            raise RuntimeError(f"Tavily could not extract content from {url}: {reason}")
        return str(response["results"][0]["raw_content"])
