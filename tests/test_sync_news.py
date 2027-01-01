"""Unit tests for sync_news."""

from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

import sync_news


class NormalizeAndDedupTests(unittest.TestCase):
    def test_compute_article_id_deterministic(self) -> None:
        first = sync_news.compute_article_id("2027-01-01", "OpenAI Releases GPT-5.2")
        second = sync_news.compute_article_id("2027-01-01", "  openai releases gpt-5.2 ")
        self.assertEqual(first, second)
        self.assertRegex(first, r"^20270101\.[0-9a-f]{8}$")

    def test_normalize_and_deduplicate_handles_aliases_and_clamping(self) -> None:
        raw_items = [
            {
                "title": "  OpenAI launches new agent  ",
                "date": "2027-01-01",
                "sourceUrl": "https://openai.com/news/agent/",
                "shocking": 1.4,
                "entity": [{"name": "OpenAI", "type": "Company"}],
                "location": [{"name": "USA"}],
                "topics": [{"name": "AI"}],
                "keywords": [{"name": "agents"}],
            },
            {
                "title": "Duplicate by URL",
                "date": "2027-01-01",
                "source_url": "https://openai.com/news/agent",
                "shocking": 0.2,
            },
            {
                "title": "No URL item",
                "date": "invalid-date",
                "source_url": "ftp://bad",
                "shocking": -0.5,
            },
            {
                "title": "no url item",
                "date": "2027-01-01",
                "source_url": "",
                "shocking": 0.5,
            },
        ]
        articles = sync_news.deduplicate_articles(raw_items, default_date="2027-01-01")
        self.assertEqual(len(articles), 2)
        self.assertEqual(articles[0]["shocking"], 1.0)
        self.assertEqual(articles[0]["source_url"], "https://openai.com/news/agent/")
        self.assertEqual(articles[1]["date"], "2027-01-01")
        self.assertEqual(articles[1]["shocking"], 0.0)
        self.assertEqual(articles[1]["source_url"], "")

    def test_to_sheet_row_uses_compact_json_and_7_columns(self) -> None:
        article = sync_news.normalize_article(
            {
                "title": "Test Story",
                "date": "2027-01-01",
                "source_url": "https://example.com/story",
                "shocking": 0.85,
                "entity": [{"name": "OpenAI", "type": "Company"}],
                "location": [{"name": "US"}],
                "topics": [{"name": "AI"}],
                "keywords": [{"name": "llm"}],
            },
            default_date="2027-01-01",
        )
        assert article is not None
        row = sync_news.to_sheet_row(article)
        self.assertEqual(
            list(row.keys()),
            ["title", "date", "shocking", "entity", "topics", "keywords", "source_url"],
        )
        self.assertEqual(row["entity"], '[{"name":"OpenAI","type":"Company"}]')
        self.assertEqual(row["topics"], '[{"name":"AI"}]')
        self.assertEqual(row["keywords"], '[{"name":"llm"}]')

    def test_deduplicate_respects_limit(self) -> None:
        items = [
            {"title": f"Story {i}", "date": "2027-01-01", "source_url": f"https://x.com/{i}"}
            for i in range(5)
        ]
        articles = sync_news.deduplicate_articles(items, default_date="2027-01-01", limit=2)
        self.assertEqual(len(articles), 2)


class QueryAndSheetTests(unittest.TestCase):
    def test_parse_queries_default_vs_custom(self) -> None:
        self.assertEqual(len(sync_news.parse_queries(None)), 3)
        self.assertEqual(
            sync_news.parse_queries("AI agents; Startup funding; ai agents"),
            ["AI agents", "Startup funding"],
        )

    @patch("sync_news.requests.post")
    def test_main_writes_hot_overwrite_and_dump_append(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"status": "ok", "written": 1}
        mock_post.return_value = mock_resp

        sample_articles = [
            {
                "id": "20270101.1234abcd",
                "title": "AI Breakthrough",
                "date": "2027-01-01",
                "shocking": 0.9,
                "entity": [{"name": "Acme", "type": "Company"}],
                "location": [],
                "topics": [{"name": "AI"}],
                "keywords": [{"name": "breakthrough"}],
                "source_url": "https://example.com/news",
            }
        ]
        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "test-key",
                    "GOOGLE_SHEET_WEB_APP_URL": "https://script.google.com/macros/s/test/exec",
                    "GOOGLE_SHEET_TOKEN": "secret",
                },
            ),
            patch("sync_news.fetch_news_articles", return_value=sample_articles),
        ):
            code = sync_news.main(["--date", "2027-01-01", "--limit", "10"])

        self.assertEqual(code, 0)
        self.assertEqual(mock_post.call_count, 2)
        first_payload = mock_post.call_args_list[0].kwargs["json"]
        second_payload = mock_post.call_args_list[1].kwargs["json"]
        self.assertEqual((first_payload["sheet"], first_payload["mode"]), ("hot", "overwrite"))
        self.assertEqual((second_payload["sheet"], second_payload["mode"]), ("dump", "append"))

    @patch("sync_news.requests.post")
    def test_main_skips_writes_when_zero_articles(self, mock_post: MagicMock) -> None:
        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "test-key",
                    "GOOGLE_SHEET_WEB_APP_URL": "https://script.google.com/macros/s/test/exec",
                    "GOOGLE_SHEET_TOKEN": "secret",
                },
            ),
            patch("sync_news.fetch_news_articles", return_value=[]),
        ):
            code = sync_news.main([])

        self.assertEqual(code, 1)
        mock_post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
