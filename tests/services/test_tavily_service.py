"""Tests for TavilyService."""

from unittest.mock import MagicMock

import pytest

from appdevcommons import TavilyService


class TestTavilyServiceSearch:
    """Test cases for TavilyService.search."""

    def test_search_returns_dict(self):
        """Test that search returns the Tavily response as a dict."""
        tavily_client = MagicMock()
        tavily_client.search.return_value = {"results": [{"title": "result 1"}]}

        result = TavilyService.search("test query", tavily_client)

        assert isinstance(result, dict)
        assert result == {"results": [{"title": "result 1"}]}

    def test_search_uses_default_params(self):
        """Test that search passes default search_depth and max_results."""
        tavily_client = MagicMock()
        tavily_client.search.return_value = {"results": []}

        TavilyService.search("test query", tavily_client)

        tavily_client.search.assert_called_once_with(
            query="test query",
            search_depth="basic",
            max_results=5,
        )

    def test_search_passes_custom_params(self):
        """Test that search passes custom search_depth and max_results."""
        tavily_client = MagicMock()
        tavily_client.search.return_value = {"results": []}

        TavilyService.search("test query", tavily_client, search_depth="advanced", max_results=10)

        tavily_client.search.assert_called_once_with(
            query="test query",
            search_depth="advanced",
            max_results=10,
        )

    def test_search_static_method(self):
        """Test that search can be called as a static method or instance method."""
        tavily_client = MagicMock()
        tavily_client.search.return_value = {"results": []}

        result1 = TavilyService.search("query", tavily_client)
        assert isinstance(result1, dict)

        service = TavilyService()
        result2 = service.search("query", tavily_client)
        assert isinstance(result2, dict)


class TestTavilyServiceExtract:
    """Test cases for TavilyService.extract."""

    def test_extract_returns_raw_content(self):
        """Test that extract returns the raw markdown content of a page."""
        tavily_client = MagicMock()
        tavily_client.extract.return_value = {
            "results": [{"raw_content": "# Page content"}],
        }

        result = TavilyService.extract("https://example.com", tavily_client)

        assert result == "# Page content"
        tavily_client.extract.assert_called_once_with(
            urls="https://example.com", format="markdown"
        )

    def test_extract_raises_when_no_results_with_failure_reason(self):
        """Test that extract raises RuntimeError with the failure reason when present."""
        tavily_client = MagicMock()
        tavily_client.extract.return_value = {
            "results": [],
            "failed_results": [{"error": "invalid URL"}],
        }

        with pytest.raises(RuntimeError, match="invalid URL"):
            TavilyService.extract("https://bad-url.com", tavily_client)

    def test_extract_raises_with_unknown_error_when_no_failed_results(self):
        """Test that extract raises RuntimeError with unknown error when failed_results is absent."""
        tavily_client = MagicMock()
        tavily_client.extract.return_value = {"results": []}

        with pytest.raises(RuntimeError, match="unknown error"):
            TavilyService.extract("https://example.com", tavily_client)

    def test_extract_static_method(self):
        """Test that extract can be called as a static method or instance method."""
        tavily_client = MagicMock()
        tavily_client.extract.return_value = {"results": [{"raw_content": "content"}]}

        result1 = TavilyService.extract("https://example.com", tavily_client)
        assert result1 == "content"

        service = TavilyService()
        result2 = service.extract("https://example.com", tavily_client)
        assert result2 == "content"
