"""Unit and integration tests for voice_insights."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import httpx
from pptx import Presentation

from voice_insights.analytics import compute_insights
from voice_insights.client import LangfuseAPIError, LangfuseClient
from voice_insights.config import AppConfig
from voice_insights.demo import build_demo_dataset
from voice_insights.normalizer import normalize_dataset
from voice_insights.presentations import generate_pptx_presentation
from voice_insights.reports import generate_html_report, generate_markdown_report


class TestConfigAndClient(unittest.TestCase):
    def test_intranet_config_ssl_and_base_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "\n".join(
                    [
                        "LANGFUSE_BASE_URL=https://langfuse.corp.internal/",
                        "LANGFUSE_PUBLIC_KEY=pk-lf-test",
                        "LANGFUSE_SECRET_KEY=sk-lf-secret",
                        "LANGFUSE_VERIFY_SSL=false",
                        "LANGFUSE_TRUST_ENV=false",
                        "CALL_GROUP_BY=session",
                    ]
                ),
                encoding="utf-8",
            )
            cfg = AppConfig.from_env(env_file=env_file)
            self.assertEqual(cfg.base_url, "https://langfuse.corp.internal")
            self.assertIs(cfg.verify_ssl, False)
            self.assertIs(cfg.trust_env, False)
            self.assertEqual(cfg.call_group_by, "session")

    def test_client_pagination_and_v1_fallback(self) -> None:
        seen_paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_paths.append(request.url.path)
            # Check Basic auth header exists
            self.assertIn("authorization", request.headers)

            if request.url.path == "/api/public/traces":
                page = int(request.url.params.get("page", "1"))
                if page == 1:
                    return httpx.Response(
                        200,
                        json={
                            "data": [{"id": "t1", "timestamp": "2026-12-20T10:00:00Z"}],
                            "meta": {"totalPages": 2},
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "data": [{"id": "t2", "timestamp": "2026-12-20T11:00:00Z"}],
                        "meta": {"totalPages": 2},
                    },
                )
            if request.url.path == "/api/public/v2/observations":
                # Simulate older self-hosted intranet Langfuse without v2 endpoint
                return httpx.Response(404, json={"message": "Not Found"})
            if request.url.path == "/api/public/observations":
                return httpx.Response(
                    200,
                    json={
                        "data": [{"id": "o1", "traceId": "t1", "type": "GENERATION", "output": "Hello"}],
                        "meta": {"totalPages": 1},
                    },
                )
            if request.url.path in {"/api/public/v3/scores", "/api/public/v2/scores"}:
                return httpx.Response(404, json={"message": "Not Found"})
            if request.url.path == "/api/public/scores":
                return httpx.Response(
                    200,
                    json={
                        "data": [{"id": "s1", "traceId": "t1", "name": "disposition", "stringValue": "qualified"}],
                        "meta": {"totalPages": 1},
                    },
                )
            return httpx.Response(404)

        cfg = AppConfig(
            langfuse_host="https://langfuse.intranet.local",
            langfuse_public_key="pk-test",
            langfuse_secret_key="sk-test",
        )
        mock_http = httpx.Client(
            base_url=cfg.base_url,
            auth=(cfg.langfuse_public_key, cfg.langfuse_secret_key),
            transport=httpx.MockTransport(handler),
        )
        with LangfuseClient(cfg, http_client=mock_http) as client:
            dataset = client.fetch_dataset()

        self.assertEqual(len(dataset["traces"]), 2)
        self.assertEqual(len(dataset["observations"]), 1)
        self.assertEqual(dataset["api_versions"]["observations"], "v1")
        self.assertEqual(len(dataset["scores"]), 1)
        self.assertIn("/api/public/v2/observations", seen_paths)
        self.assertIn("/api/public/observations", seen_paths)

    def test_client_auth_failure_raises_actionable_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"message": "Invalid credentials"})

        cfg = AppConfig(
            langfuse_host="https://langfuse.intranet.local",
            langfuse_public_key="bad",
            langfuse_secret_key="bad",
        )
        mock_http = httpx.Client(
            base_url=cfg.base_url,
            transport=httpx.MockTransport(handler),
        )
        with LangfuseClient(cfg, http_client=mock_http) as client:
            with self.assertRaises(LangfuseAPIError) as ctx:
                client.fetch_traces()
        self.assertIn("Authentication failed", str(ctx.exception))


class TestNormalizationAnalyticsAndOutputs(unittest.TestCase):
    def test_session_grouping_dedups_turns(self) -> None:
        dataset = {
            "traces": [
                {"id": "t1", "sessionId": "sess-1", "timestamp": "2026-12-20T10:00:00Z"},
                {"id": "t2", "sessionId": "sess-1", "timestamp": "2026-12-20T10:00:30Z"},
            ],
            "observations": [
                {
                    "id": "o1",
                    "traceId": "t1",
                    "type": "GENERATION",
                    "name": "llm-turn",
                    "model": "gpt-4o-mini",
                    "startTime": "2026-12-20T10:00:00Z",
                    "endTime": "2026-12-20T10:00:01Z",
                    "input": [{"role": "user", "content": "Hi, I use Airtel right now."}],
                    "output": {"role": "assistant", "content": "Great! What is your pincode?"},
                    "calculatedTotalCost": 0.002,
                },
                {
                    "id": "o2",
                    "traceId": "t2",
                    "type": "GENERATION",
                    "name": "llm-turn",
                    "model": "gpt-4o-mini",
                    "startTime": "2026-12-20T10:00:25Z",
                    "endTime": "2026-12-20T10:00:26.200Z",
                    "input": [
                        {"role": "user", "content": "Hi, I use Airtel right now."},
                        {"role": "assistant", "content": "Great! What is your pincode?"},
                        {"role": "user", "content": "560102, please confirm installation tomorrow."},
                    ],
                    "output": {"role": "assistant", "content": "Confirmed for tomorrow!"},
                    "calculatedTotalCost": 0.003,
                },
            ],
            "scores": [],
        }

        calls = normalize_dataset(dataset, group_by="auto")
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(call.call_id, "sess-1")
        self.assertEqual(len(call.turns), 4)
        self.assertAlmostEqual(call.total_cost_usd, 0.005, places=5)
        self.assertEqual(len(call.llm_latencies_ms), 2)

        report = compute_insights(calls)
        self.assertEqual(report.total_calls, 1)
        self.assertEqual(report.qualified_count, 1)
        self.assertIn("Airtel Xstream", report.competitors)

    def test_end_to_end_demo_pipeline_and_presentations(self) -> None:
        dataset = build_demo_dataset(num_calls=45, seed=7)
        calls = normalize_dataset(dataset, group_by="trace")
        report = compute_insights(calls, period_label="Last 7 Days")

        self.assertEqual(report.total_calls, 45)
        self.assertGreater(report.qualified_count, 0)
        self.assertGreater(report.callback_count, 0)
        self.assertIsNotNone(report.p95_llm_latency_ms)
        self.assertTrue(report.executive_takeaways)
        self.assertTrue(report.recommendations)
        # Funnel counts should be monotonically non-increasing
        counts = [s.count for s in report.funnel]
        self.assertEqual(counts, sorted(counts, reverse=True))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pptx_path = generate_pptx_presentation(report, tmp_dir / "deck.pptx")
            html_path = generate_html_report(report, tmp_dir / "report.html")
            md_path = generate_markdown_report(report, tmp_dir / "report.md")

            self.assertTrue(pptx_path.exists() and pptx_path.stat().st_size > 20_000)
            prs = Presentation(str(pptx_path))
            self.assertEqual(len(prs.slides), 8)
            chart_count = sum(
                1 for slide in prs.slides for shape in slide.shapes if shape.has_chart
            )
            self.assertGreaterEqual(chart_count, 5)

            html_text = html_path.read_text(encoding="utf-8")
            self.assertIn("Outbound Wi-Fi Voice Bot", html_text)
            self.assertNotIn("https://cdn", html_text)

            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("## Lead Qualification Funnel", md_text)


if __name__ == "__main__":
    unittest.main()
