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
                "date": "2026-12-31",
                "source_url": "ftp://bad",
                "shocking": -0.5,
            },
            {
                "title": "no url item",
                "date": "2026-12-31",
                "source_url": "",
                "shocking": 0.5,
            },
        ]
        articles = sync_news.deduplicate_articles(raw_items, default_date="2027-01-01")
        self.assertEqual(len(articles), 2)
        self.assertEqual(articles[0]["shocking"], 1.0)
        self.assertEqual(articles[0]["source_url"], "https://openai.com/news/agent/")
        self.assertEqual(articles[1]["date"], "2026-12-31")
        self.assertEqual(articles[1]["shocking"], 0.0)
        self.assertEqual(articles[1]["source_url"], "")

    def test_deduplicate_filters_out_older_and_invalid_dates(self) -> None:
        items = [
            {"title": "Old Nov News", "date": "2026-11-15", "source_url": "https://x.com/old"},
            {"title": "Future News", "date": "2027-01-02", "source_url": "https://x.com/future"},
            {"title": "Invalid Date", "date": "bad-date", "source_url": "https://x.com/bad"},
            {"title": "Yesterday News", "date": "2026-12-31", "source_url": "https://x.com/yest"},
            {"title": "Today News", "date": "2027-01-01", "source_url": "https://x.com/today"},
        ]
        articles = sync_news.deduplicate_articles(items, default_date="2027-01-01")
        self.assertEqual([a["title"] for a in articles], ["Yesterday News", "Today News"])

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
    def test_resolve_model_aliases_and_default(self) -> None:
        self.assertEqual(sync_news.DEFAULT_MODEL, "gemini-helium")
        self.assertEqual(sync_news.resolve_model(None), "gemini-helium")
        self.assertEqual(sync_news.resolve_model("helium"), "gemini-helium")
        self.assertEqual(sync_news.resolve_model("neon"), "gemini-4-neon")
        self.assertEqual(sync_news.resolve_model("flash"), "gemini-3.8-flash")
        self.assertEqual(sync_news.resolve_model("gemini-helium"), "gemini-helium")

    def test_parse_queries_default_vs_custom(self) -> None:
        defaults = sync_news.parse_queries(None)
        self.assertEqual(len(defaults), 3)
        self.assertIn("physical AI", defaults[0])
        self.assertIn("chips", defaults[0])
        self.assertEqual(sync_news.DEFAULT_PRIMARY_LIMIT, 25)
        self.assertEqual(
            sync_news.parse_queries("AI agents; Startup funding; ai agents"),
            ["AI agents", "Startup funding"],
        )

    @patch("sync_news.query_gemini_news", return_value=[])
    @patch("sync_news.genai.Client")
    def test_fetch_news_articles_applies_limit_and_limitall(
        self,
        _mock_client: MagicMock,
        mock_query: MagicMock,
    ) -> None:
        sync_news.fetch_news_articles(
            gemini_api_key="test-key",
            target_date="2027-01-01",
            queries=["q1", "q2", "q3"],
            limit=20,
            limit_all=15,
        )
        prompts = [call.args[1] for call in mock_query.call_args_list]
        self.assertIn("Return at most 20", prompts[0])
        self.assertIn("Return at most 15", prompts[1])
        self.assertIn("Return at most 15", prompts[2])

    @patch("sync_news.query_gemini_news", return_value=[])
    @patch("sync_news.genai.Client")
    def test_fetch_news_articles_defaults_secondary_prompts_to_10(
        self,
        _mock_client: MagicMock,
        mock_query: MagicMock,
    ) -> None:
        sync_news.fetch_news_articles(
            gemini_api_key="test-key",
            target_date="2027-01-01",
            queries=["q1", "q2", "q3"],
            limit=20,
        )
        prompts = [call.args[1] for call in mock_query.call_args_list]
        self.assertIn("Return at most 20", prompts[0])
        self.assertIn("Return at most 10", prompts[1])
        self.assertIn("Return at most 10", prompts[2])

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
        self.assertEqual(mock_post.call_count, 3)
        first_payload = mock_post.call_args_list[0].kwargs["json"]
        second_payload = mock_post.call_args_list[1].kwargs["json"]
        third_payload = mock_post.call_args_list[2].kwargs["json"]
        self.assertEqual((first_payload["sheet"], first_payload["mode"]), ("hot", "overwrite"))
        self.assertEqual((second_payload["sheet"], second_payload["mode"]), ("dump", "append"))
        self.assertEqual((third_payload["sheet"], third_payload["mode"]), ("log", "append"))
        self.assertEqual(
            set(third_payload["rows"][0].keys()),
            {"task", "tokenout", "tokenthinking", "time"},
        )

    def test_query_gemini_news_accumulates_usage_metadata(self) -> None:
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = MagicMock(
            text='[{"title": "A", "date": "2027-01-01", "source_url": "https://a.com"}]',
            usage_metadata=MagicMock(candidates_token_count=120, thoughts_token_count=15),
        )
        totals = {"tokenout": 0, "tokenthinking": 0}
        items = sync_news.query_gemini_news(mock_client, "prompt", usage_totals=totals)
        self.assertEqual(len(items), 1)
        self.assertEqual(totals, {"tokenout": 120, "tokenthinking": 15})

    @patch("sync_news.requests.get")
    def test_fetch_hotpick_articles_parses_sheet_rows(self, mock_get: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "status": "ok",
            "sheet": "hotpick",
            "values": [
                ["title", "date", "shocking", "entity", "topics", "keywords", "source_url"],
                [
                    "Manual Pick",
                    "2027-01-01",
                    0.95,
                    '[{"name":"Anthropic","type":"Company"}]',
                    '[{"name":"AI"}]',
                    '[{"name":"release"}]',
                    "https://anthropic.com/news/pick",
                ],
            ],
        }
        mock_get.return_value = mock_resp

        items = sync_news.fetch_hotpick_articles(
            web_app_url="https://script.google.com/macros/s/test/exec",
            token="secret",
            target_date="2027-01-01",
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Manual Pick")
        self.assertEqual(items[0]["entity"], [{"name": "Anthropic", "type": "Company"}])

    @patch("sync_news.requests.post")
    @patch("sync_news.fetch_hotpick_articles")
    def test_main_merges_hotpick_with_gemini_before_writing(
        self,
        mock_hotpick: MagicMock,
        mock_post: MagicMock,
    ) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"status": "ok", "written": 2}
        mock_post.return_value = mock_resp

        mock_hotpick.return_value = [
            {
                "title": "Manual Pick",
                "date": "2027-01-01",
                "shocking": 0.95,
                "entity": [],
                "topics": [],
                "keywords": [],
                "source_url": "https://example.com/shared",
            }
        ]
        gemini_articles = [
            {
                "id": "20270101.1111aaaa",
                "title": "Duplicate From Gemini",
                "date": "2027-01-01",
                "shocking": 0.5,
                "entity": [],
                "location": [],
                "topics": [],
                "keywords": [],
                "source_url": "https://example.com/shared/",
            },
            {
                "id": "20270101.2222bbbb",
                "title": "Gemini Only",
                "date": "2027-01-01",
                "shocking": 0.8,
                "entity": [],
                "location": [],
                "topics": [],
                "keywords": [],
                "source_url": "https://example.com/gemini",
            },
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
            patch("sync_news.fetch_news_articles", return_value=gemini_articles),
        ):
            code = sync_news.main(["--date", "2027-01-01"])

        self.assertEqual(code, 0)
        hot_rows = mock_post.call_args_list[0].kwargs["json"]["rows"]
        dump_rows = mock_post.call_args_list[1].kwargs["json"]["rows"]
        self.assertEqual([r["title"] for r in hot_rows], ["Manual Pick", "Gemini Only"])
        self.assertEqual([r["title"] for r in dump_rows], ["Manual Pick", "Gemini Only"])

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
