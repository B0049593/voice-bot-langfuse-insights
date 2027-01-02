"""Unit tests for the leadership hourly Telegram digest and get_tech_alert_metrics."""

from __future__ import annotations

import html
import re
import tempfile
import unittest
from pathlib import Path

from voice_insights.alerting.leadership_digest import (
    CircleRow,
    LeadershipDigestData,
    ModelStats,
    build_circle_insights,
    compute_status,
    conv_trend_word,
    format_arrow_delta,
    format_count_delta,
    format_pct_change,
    format_pp_delta,
    render_leadership_digest,
    safe_pct,
    sort_circles,
)
from voice_insights.alerting.monitor import get_tech_alert_metrics
from voice_insights.alerting.store import MetricsStore
from voice_insights.alerting.telegram import TelegramConfig, _parse_chat_ids


def _unwrap_pre(rendered: str) -> str:
    assert rendered.startswith("<pre>") and rendered.endswith("</pre>")
    return html.unescape(rendered[5:-6])


class TestLeadershipDigest(unittest.TestCase):
    def test_conversion_maths_and_trend_words(self) -> None:
        self.assertEqual(round(safe_pct(24, 252), 1), 9.5)
        self.assertEqual(round(safe_pct(24, 466), 1), 5.2)
        self.assertEqual(conv_trend_word(1.0), "up")
        self.assertEqual(conv_trend_word(2.5), "up")
        self.assertEqual(conv_trend_word(-1.0), "down")
        self.assertEqual(conv_trend_word(-3.2), "down")
        self.assertEqual(conv_trend_word(0.9), "steady")
        self.assertEqual(conv_trend_word(-0.9), "steady")
        self.assertEqual(conv_trend_word(0.0), "steady")
        self.assertEqual(conv_trend_word(None), "steady")

    def test_delta_formatting(self) -> None:
        self.assertEqual(format_count_delta(466, 132), "(+334)")
        self.assertEqual(format_count_delta(466, 132, "vs yesterday"), "(+334 vs yesterday)")
        self.assertEqual(format_count_delta(10, 15), "(-5)")
        self.assertEqual(format_count_delta(10, 10), "(+0)")
        self.assertEqual(format_count_delta(10, None), "(n/a)")

        self.assertEqual(format_pp_delta(1.2), "(+1.2pp)")
        self.assertEqual(format_pp_delta(-0.1), "(-0.1pp)")
        self.assertEqual(format_pp_delta(-0.1, unit="%"), "(-0.1%)")
        self.assertEqual(format_pp_delta(None), "(n/a)")
        self.assertEqual(format_pct_change(47, 18), "(+161% vs yesterday)")
        self.assertEqual(format_pct_change(10, 0), "(+100% vs yesterday)")
        self.assertEqual(format_pct_change(0, 0), "(0% vs yesterday)")
        self.assertEqual(format_pct_change(10, None), "(n/a vs yesterday)")

        self.assertEqual(format_arrow_delta(8.8), "▲8.8")
        self.assertEqual(format_arrow_delta(-9.5), "▼9.5")
        self.assertEqual(format_arrow_delta(0.0), "–")
        self.assertEqual(format_arrow_delta(-0.04), "–")
        self.assertEqual(format_arrow_delta(None), "–")

    def test_low_volume_flagging_and_circle_sorting(self) -> None:
        circles = [
            CircleRow("PB", calls=34, spoke=11, bookings=3, conv_override=27.3, delta_pp_override=27.3),
            CircleRow("UPE", calls=189, spoke=113, bookings=11, conv_override=9.7, delta_pp_override=-9.5),
            CircleRow("BHJ", calls=54, spoke=32, bookings=3, conv_override=9.4, delta_pp_override=1.0),
            CircleRow("HP", calls=66, spoke=34, bookings=3, conv_override=8.8, delta_pp_override=8.8),
            CircleRow("UPW", calls=39, spoke=20, bookings=1, conv_override=5.0, delta_pp_override=-4.1),
            CircleRow("DEL", calls=14, spoke=7, bookings=0, conv_override=0.0, delta_pp_override=0.0),
            CircleRow("CUSTOM", calls=10, spoke=5, bookings=0),
        ]
        ordered = sort_circles(circles)
        self.assertEqual(
            [c["label"] for c in ordered],
            [
                "UPE",
                "HP",
                "BHJ",
                "UPW",
                "PB*",
                "Del*",
                "CUSTOM*",
            ],
        )
        insights = build_circle_insights(ordered, total_bookings=21)
        self.assertEqual(len(insights), 3)
        self.assertTrue(insights[0].startswith("👉 UPE leads") and "— watch." in insights[0])
        self.assertIn("UPW", insights[1])
        self.assertEqual(insights[2], "👉 Zero bookings so far: Del, CUSTOM.")

    def test_total_reconciliation_and_discrepancy_warnings(self) -> None:
        data = LeadershipDigestData(
            report_date="2026-12-30",
            window_end_hour=10,
            answered=466,
            spoke=252,
            silent=171,
            voicemail=43,
            agreed=27,
            bookings=24,
            drop10s_count=169,
            bot_accurate_count=219,
            hallucinations=2,
            false_link_claims=0,
            cbo_link_fail_counter=2,  # Intentionally differs from agreed - bookings = 3
            y_answered=132,
            y_bookings=8,
            y_conv_spoke_override=9.6,
            circles=[
                # Intentionally sums to 465 instead of 466
                CircleRow("UPE", calls=400, spoke=210, bookings=20, y_spoke=80, y_bookings=10),
                CircleRow("HP", calls=65, spoke=42, bookings=4, y_spoke=20, y_bookings=1),
            ],
            gpt=ModelStats("GPT-4.1", 277, 141, 10, 1.8),
            gemini=ModelStats("Gemini", 189, 111, 14, 1.7),
            last_hr_latency_sec=2.1,
            speech_drops=1,
            timeouts=2,
        )
        with self.assertLogs("voice_insights.alerting.leadership_digest", level="WARNING") as cm:
            rendered = render_leadership_digest(data)
        text = _unwrap_pre(rendered)

        self.assertTrue(any("Circle sum differs from funnel TOTAL" in m and "465" in m and "466" in m for m in cm.output))
        self.assertTrue(any("Booking-link failure discrepancy" in m for m in cm.output))

        # Single source of truth across SUMMARY, Funnel, and TOT.
        self.assertIn("🧭 SUMMARY", text)
        self.assertIsNotNone(re.search(r"TOT\.\s+466\s+24\s+9\.5\s+▼0\.1", text))
        self.assertIn("Conv (spoke):   9.5% (-0.1pp)", text)
        self.assertIn("24 bookings (+16, +200% vs Y:8)", text)
        self.assertIn("Conversion steady: 9.5% (-0.1%)", text)

        # Mobile iPhone Telegram <pre> width check: every tabular/funnel row must stay <= 35 chars
        for ln in text.splitlines():
            if ln.startswith(("Answered", " ├", " └", "Agreed", "Bookings", "Conv (", "Drop ", "Cir. ", "UPE", "HP", "TOT.", "Calls ", "Conversion ", "Avg reply ")):
                self.assertLessEqual(len(ln), 35, f"Line exceeds 35-char mobile width ({len(ln)}): {ln!r}")

        for forbidden in ("Disposition", "circleId", "get_prospective_plans", "HTTP 400", "ACTIVE ALERTS"):
            self.assertNotIn(forbidden, text)
        self.assertLess(len(rendered), 4096)

    def test_divide_by_zero_guards(self) -> None:
        data = LeadershipDigestData(
            report_date="2026-12-30",
            window_end_hour=10,
            answered=0,
            spoke=0,
            silent=0,
            voicemail=0,
            agreed=0,
            bookings=0,
            drop10s_count=0,
            bot_accurate_count=0,
            hallucinations=0,
            false_link_claims=0,
            circles=[CircleRow("DEL", calls=0, spoke=0, bookings=0)],
            gpt=ModelStats("GPT-4.1", 0, 0, 0, None),
            gemini=ModelStats("Gemini", 0, 0, 0, None),
            last_hr_latency_sec=None,
        )
        rendered = render_leadership_digest(data)
        text = _unwrap_pre(rendered)
        for bad in ("NaN", "Infinity", "None"):
            self.assertNotIn(bad, text)
        self.assertIsNone(re.search(r"\b(?:nan|inf)\b", text, re.I))
        self.assertIn("0.0%", text)
        self.assertIn("(n/a)", text)

    def test_status_logic(self) -> None:
        # P0: 0 bookings after 2+ hours
        self.assertEqual(compute_status(0, 0, 0, None, 1.0, hours_elapsed=2)[:2], ("🔴", "P0"))
        # Not P0 in hour 1 with 0 bookings
        self.assertEqual(compute_status(0, 0, 0, None, 1.0, hours_elapsed=1)[:2], ("🟢", "HEALTHY"))
        # P0: booking-link fail >= 25% of agreed
        self.assertEqual(compute_status(6, 8, 2, 0.0, 1.0, hours_elapsed=2)[:2], ("🔴", "P0"))
        # P0: conv_spoke drop >= 5pp
        self.assertEqual(compute_status(20, 20, 0, -5.0, 1.0, hours_elapsed=3)[:2], ("🔴", "P0"))
        # WATCH: any booking-link failure > 0 (below 25%)
        self.assertEqual(compute_status(24, 27, 3, -0.1, 1.2, hours_elapsed=1)[:2], ("🟠", "WATCH"))
        # WATCH: conv drop >= 2pp
        self.assertEqual(compute_status(20, 20, 0, -2.5, 1.0, hours_elapsed=3)[:2], ("🟠", "WATCH"))
        # WATCH: latency > 1.5s
        self.assertEqual(compute_status(20, 20, 0, 0.5, 1.8, hours_elapsed=3)[:2], ("🟠", "WATCH"))
        # HEALTHY: all clear
        self.assertEqual(compute_status(20, 20, 0, 0.5, 1.2, hours_elapsed=3)[:2], ("🟢", "HEALTHY"))

    def test_html_escaping_and_tech_alert_metrics(self) -> None:
        data = LeadershipDigestData(
            report_date="2026-12-30",
            window_end_hour=10,
            answered=100,
            spoke=50,
            silent=40,
            voicemail=10,
            agreed=5,
            bookings=5,
            drop10s_count=20,
            bot_accurate_count=45,
            hallucinations=0,
            false_link_claims=0,
            circles=[CircleRow("BHJ", calls=100, spoke=50, bookings=5)],
            gpt=ModelStats("GPT-4.1", 50, 25, 2, 1.2),
            gemini=ModelStats("Gemini", 50, 25, 3, 1.1),
            last_hr_latency_sec=1.2,
        )
        rendered = render_leadership_digest(data)
        self.assertIn("A&amp;B", render_leadership_digest(
            LeadershipDigestData(
                report_date="2026-12-30", window_end_hour=10, answered=10, spoke=5, silent=4, voicemail=1,
                agreed=1, bookings=1, drop10s_count=2, bot_accurate_count=5, hallucinations=0, false_link_claims=0,
                circles=[CircleRow("A&B", calls=10, spoke=5, bookings=1)],
            )
        ))
        self.assertIn("(&lt;1.5s goal)", rendered)
        self.assertIn("✅ Gemini better", rendered)

        with tempfile.TemporaryDirectory() as td:
            store = MetricsStore(Path(td) / "test.db")
            summary = {
                "date_ist": "2026-12-30",
                "hour_ist": 9,
                "all_connected": 50,
                "human_spoken": 30,
                "silent_calls": 15,
                "voicemail_calls": 5,
                "engaged_calls": 20,
                "lt10s_calls": 15,
                "agreed": 5,
                "cbo_triggered": 5,
                "booked": 4,
                "cbo_perm_fail": 1,
                "gpp_missing_circle": 10,
                "crm_400_fail": 30,
                "uniq_tool_total": 200,
                "uniq_tool_failed": 41,
                "perf_well_human": 27,
                "hard_halluc": 0,
                "halluc_links": 0,
                "wa_overpromises": 0,
                "stt_errors": 0,
                "llm_timeouts": 0,
                "disp_errors": 0,
                "p50_llm_ms": 1800.0,
                "p95_llm_ms": 2400.0,
                "p50_ttft_ms": 1300.0,
                "p50_stt_ms": 220.0,
                "p95_stt_ms": 400.0,
                "p50_tts_ttfb_ms": 135.0,
                "p50_v2v_ms": 2100.0,
                "p95_v2v_ms": 3400.0,
                "cost_usd": 2.5,
                "sample_traces": {},
            }
            circles = [
                {
                    "circle": "HP",
                    "all_connected": 50,
                    "human_spoken": 30,
                    "agreed": 5,
                    "cbo_triggered": 5,
                    "booked": 4,
                    "cbo_perm_fail": 1,
                    "gpp_missing_circle": 10,
                    "crm_400_fail": 30,
                    "uniq_tool_total": 200,
                    "uniq_tool_failed": 41,
                    "perf_well_human": 27,
                    "hard_halluc": 0,
                }
            ]
            models = [
                {
                    "model_family": "GPT-4.1 (gpt-4.1-wifi-bot)",
                    "all_connected": 50,
                    "human_spoken": 30,
                    "agreed": 5,
                    "cbo_triggered": 5,
                    "booked": 4,
                    "cbo_perm_fail": 1,
                    "crm_400_fail": 30,
                    "uniq_tool_total": 200,
                    "uniq_tool_failed": 41,
                    "stt_errors": 0,
                    "llm_timeouts": 0,
                    "p50_llm_ms": 1800.0,
                    "p95_llm_ms": 2400.0,
                }
            ]
            store.upsert_hour(summary, circles, models)
            tech = get_tech_alert_metrics(store, summary, circles, models)
            self.assertEqual(tech["day_disposition_400_count"], 30)
            self.assertEqual(tech["day_disposition_400_pct"], 60.0)
            self.assertEqual(tech["day_missing_circle_id_count"], 10)
            self.assertEqual(tech["per_circle"]["HP"]["disposition_400_pct"], 60.0)
            self.assertGreaterEqual(len(tech["evaluated_alerts"]), 2)

    def test_payments_rendering_and_mobile_width(self) -> None:
        data = LeadershipDigestData(
            report_date="2026-12-30",
            window_end_hour=14,
            answered=1850,
            spoke=1010,
            silent=640,
            voicemail=200,
            agreed=104,
            bookings=94,
            drop10s_count=650,
            bot_accurate_count=880,
            hallucinations=3,
            false_link_claims=1,
            y_answered=900,
            y_spoke=500,
            y_silent=300,
            y_voicemail=100,
            y_agreed=65,
            y_bookings=55,
            y_drop10s_count=320,
            paid=5,
            y_paid=6,
            circles=[
                CircleRow("UPE", calls=600, spoke=320, bookings=40, paid=1, y_spoke=180, y_bookings=24),
                CircleRow("BHJ", calls=300, spoke=160, bookings=18, paid=1, y_spoke=100, y_bookings=10),
                CircleRow("PB", calls=140, spoke=70, bookings=8, paid=2, y_spoke=50, y_bookings=4),
                CircleRow("HP", calls=220, spoke=110, bookings=10, paid=1, y_spoke=60, y_bookings=3),
            ],
            gpt=ModelStats("GPT-4.1", 1100, 600, 36, 1.8, paid=3),
            gemini=ModelStats("Gemini", 750, 410, 58, 1.7, paid=2),
            last_hr_latency_sec=1.9,
            speech_drops=1,
            timeouts=2,
        )
        rendered = render_leadership_digest(data)
        text = _unwrap_pre(rendered)
        self.assertIn("94 bookings (+39, +71% vs Y:55)", text)
        self.assertIn("5 paid (-1 vs Y)", text)
        self.assertIn("5.3% of bk | 0.27% of ans", text)
        self.assertIn("Paid ........    5 (-1)", text)
        self.assertIn("Paid/Booked:    5.3% (-5.6pp)", text)
        self.assertIn("Paid/Answered: 0.27% (-0.40pp)", text)
        self.assertIsNone(re.search(r"Paid\s+3\s+2", text))
        self.assertIsNotNone(re.search(r"Cir\.\s+Call\s+Bk\s+Pd\s+Pd%\s+C%\s+vs Y", text))
        self.assertIsNotNone(re.search(r"UPE\s+600\s+40\s+1\s+0\.17\s+12\.5", text))
        self.assertIsNotNone(re.search(r"PB\s+140\s+8\s+2\s+1\.43\s+11\.4", text))
        self.assertIsNotNone(re.search(r"TOT\.\s+1850\s+94\s+5\s+0\.27\s+9\.3", text))
        for ln in text.splitlines():
            if ln.startswith(("Answered", " ├", " └", "Agreed", "Bookings", "Paid", "Conv (", "Drop ", "Cir. ", "UPE", "BHJ", "PB", "HP", "TOT.", "Calls ", "Conversion ", "Avg reply ")):
                self.assertLessEqual(len(ln), 35, f"Line exceeds 35-char mobile width ({len(ln)}): {ln!r}")
        self.assertLess(len(rendered), 4096)
    def test_telegram_multi_chat_id_parsing(self) -> None:
        self.assertEqual(_parse_chat_ids("673911186, -5474169548, 673911186"), ["673911186", "-5474169548"])
        self.assertEqual(_parse_chat_ids(""), [])

        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            env_path.write_text(
                "TELEGRAM_BOT_TOKEN=123:abc\n"
                "TELEGRAM_CHAT_ID=673911186,-5474169548,-5436270014\n"
                "TELEGRAM_ALERTS_CHAT_ID=\n",
                encoding="utf-8",
            )
            import os
            from unittest.mock import patch

            with patch.dict(os.environ, {}, clear=True):
                cfg = TelegramConfig.from_env(env_path, require_chat_id=True)
                self.assertEqual(cfg.digest_chat_ids, ["673911186", "-5474169548", "-5436270014"])
                # Blank TELEGRAM_ALERTS_CHAT_ID must NOT fall back to all digest groups
                self.assertEqual(cfg.alerts_chat_ids, [])
                self.assertEqual(cfg.digest_chat_id, "673911186")
                self.assertEqual(cfg.alerts_chat_id, "")

            env_path.write_text(
                "TELEGRAM_BOT_TOKEN=123:abc\n"
                "TELEGRAM_CHAT_ID=673911186,-5474169548,-5436270014\n"
                "TELEGRAM_ALERTS_CHAT_ID=673911186,-5474169548\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                cfg = TelegramConfig.from_env(env_path, require_chat_id=True)
                self.assertEqual(cfg.digest_chat_ids, ["673911186", "-5474169548", "-5436270014"])
                self.assertEqual(cfg.alerts_chat_ids, ["673911186", "-5474169548"])
                self.assertEqual(cfg.alerts_chat_id, "673911186")

    def test_fetch_taskmanager_payments_retries_and_aggregates(self) -> None:
        import os
        import sys
        from types import SimpleNamespace
        from unittest.mock import patch

        from voice_insights.alerting.payments import fetch_taskmanager_payments

        executed: list[tuple[str, tuple]] = []
        attempts = {"n": 0}

        class FakeCursor:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, sql, params=None):
                executed.append((sql, params))
                if "WITH th AS" in sql:
                    attempts["n"] += 1
                    if attempts["n"] == 1:
                        raise RuntimeError("canceling statement due to statement timeout")

            def fetchall(self):
                return [
                    ("UPE", 2, 4),
                    ("DEL", 0, 2),
                    ("PB", 1, 0),
                    (None, 1, 0),
                ]

        class FakeConn:
            def set_session(self, readonly=False, autocommit=False):
                assert readonly is True and autocommit is True

            def set_client_encoding(self, enc):
                assert enc == "UTF8"

            def cursor(self):
                return FakeCursor()

            def close(self):
                pass

        fake_psycopg2 = SimpleNamespace(connect=lambda **kwargs: FakeConn())
        env = {
            "TASKMANAGER_DB_HOST": "10.0.0.1",
            "TASKMANAGER_DB_NAME": "task_manager_service",
            "TASKMANAGER_DB_USER": "reader",
            "TASKMANAGER_DB_PASSWORD": "secret",
            "TASKMANAGER_DB_STATEMENT_TIMEOUT_SEC": "90",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.dict(sys.modules, {"psycopg2": fake_psycopg2}),
            patch("voice_insights.alerting.payments.time.sleep") as mock_sleep,
        ):
            stats = fetch_taskmanager_payments("2026-12-30", 17)

        self.assertIsNotNone(stats)
        assert stats is not None
        self.assertEqual(attempts["n"], 2)
        mock_sleep.assert_called_once()
        self.assertEqual(stats.today_total, 4)
        self.assertEqual(stats.yesterday_total, 6)
        self.assertEqual(stats.today_by_circle, {"UPE": 2, "PB": 1, "UNKNOWN": 1})
        self.assertEqual(stats.yesterday_by_circle, {"UPE": 4, "DEL": 2})
        timeout_calls = [p for sql, p in executed if "statement_timeout" in sql]
        self.assertEqual(timeout_calls, [("90s",), ("90s",)])

    def test_next_update_shows_next_day_date_on_last_message(self) -> None:
        base_kwargs = dict(
            report_date="2026-12-30",
            answered=100,
            spoke=60,
            silent=30,
            voicemail=10,
            agreed=10,
            bookings=9,
            drop10s_count=20,
            bot_accurate_count=55,
            hallucinations=0,
            false_link_claims=0,
        )
        # Regular daytime message -> time only
        day_text = _unwrap_pre(
            render_leadership_digest(
                LeadershipDigestData(window_end_hour=17, next_update_hour=18, **base_kwargs)
            )
        )
        self.assertIn("Next update: 18:05 IST", day_text)
        self.assertNotIn("31-Dec-2026", day_text)

        # Last message of the day (21:05 IST, Till 21:00 IST) -> date + time of next day (10:05 IST)
        eod_text = _unwrap_pre(
            render_leadership_digest(
                LeadershipDigestData(
                    window_end_hour=21,
                    next_update_hour=10,
                    next_update_is_next_day=True,
                    **base_kwargs,
                )
            )
        )
        self.assertIn("Next update: 31-Dec-2026 10:05 IST", eod_text)
        for ln in eod_text.splitlines():
            if ln.startswith("Next update:"):
                self.assertLessEqual(len(ln), 35, f"Next update line too wide ({len(ln)}): {ln!r}")

        # Auto-detect next day even when next_update_is_next_day is omitted at window_end_hour=21
        auto_text = _unwrap_pre(
            render_leadership_digest(LeadershipDigestData(window_end_hour=21, **base_kwargs))
        )
        self.assertIn("Next update: 31-Dec-2026 10:05 IST", auto_text)

    def test_executive_scorecard_rendering_and_opt_in_chat_ids(self) -> None:
        from voice_insights.alerting.executive_scorecard import (
            ExecutiveScorecardData,
            render_executive_scorecard,
        )

        data = ExecutiveScorecardData(
            report_date="2026-12-31",
            window_end_hour=14,
            answered=2112,
            spoke=1099,
            engaged=711,
            agreed=74,
            cbo_triggered=72,
            bookings=69,
            hard_halluc=4,
            halluc_links=2,
            stt_errors=3,
            llm_timeouts=6,
            paid=3,
            circles=[
                CircleRow("DEL", calls=74, spoke=40, bookings=8, y_spoke=40, y_bookings=1),
                CircleRow("PB", calls=140, spoke=62, bookings=10, delta_pp_override=5.7),
                CircleRow("RAJ", calls=116, spoke=65, bookings=7, delta_pp_override=-4.2),
                CircleRow("UPE", calls=442, spoke=272, bookings=22, delta_pp_override=-2.3),
                CircleRow("HAR", calls=59, spoke=37, bookings=3, delta_pp_override=1.4),
                CircleRow("HP", calls=573, spoke=238, bookings=5, delta_pp_override=-3.7),
            ],
            three_day_start_date="2026-12-29",
            three_day_end_date="2026-12-31",
            three_day_calls=9681,
            three_day_conversations=5410,
            three_day_bookings=387,
            three_day_stt_errors=6,
            three_day_llm_timeouts=37,
            three_day_hard_halluc=29,
        )
        rendered = render_executive_scorecard(data)
        text = _unwrap_pre(rendered)
        self.assertIn("🗓️ 31-Dec-2026 | Till 14:00 IST", text)
        self.assertIn("Status: 🟢 Stable & Healthy", text)
        self.assertIn("Voice stability ..... 99.6%", text)
        self.assertIn("Factual accuracy .... 99.6%", text)
        self.assertIn("Link accuracy ....... 99.8%", text)
        self.assertIn("Booking success ..... 95.8% 69/72", text)
        self.assertIn("Answered ............ 2,112", text)
        self.assertIn("Engaged .............   711", text)
        self.assertIn("Paid ................     3", text)
        self.assertIn("Conversion (engaged)   9.7%", text)
        self.assertIn("Conversion (spoke) ..  6.3%", text)
        self.assertIn("Del     74   8     20.0%  +17.5pp", text)
        self.assertIn("UPE    442  22      8.1%  #1 Vol.", text)
        self.assertIn("📈 3-DAY STABILITY (29–31 Dec)", text)
        self.assertIn("Calls handled ....... 9,681", text)
        self.assertIn("Bookings created ....   387", text)
        self.assertIn("Voice stability ..... 99.6%", text)
        self.assertIn("Factual accuracy .... 99.5%", text)
        self.assertLess(len(rendered), 4096)

        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            env_path.write_text(
                "TELEGRAM_BOT_TOKEN=123:abc\n"
                "TELEGRAM_CHAT_ID=673911186,-5474169548,-5436270014\n"
                "TELEGRAM_SCORECARD_CHAT_ID=673911186,-5436270014\n",
                encoding="utf-8",
            )
            import os
            from unittest.mock import patch

            with patch.dict(os.environ, {}, clear=True):
                cfg = TelegramConfig.from_env(env_path, require_chat_id=True)
                self.assertEqual(cfg.scorecard_chat_ids, ["673911186", "-5436270014"])
                self.assertEqual(cfg.scorecard_chat_id, "673911186")
                self.assertEqual(cfg.digest_chat_ids, ["673911186", "-5474169548", "-5436270014"])

            # Blank TELEGRAM_SCORECARD_CHAT_ID must stay empty (strictly opt-in)
            env_path.write_text(
                "TELEGRAM_BOT_TOKEN=123:abc\n"
                "TELEGRAM_CHAT_ID=673911186,-5474169548,-5436270014\n"
                "TELEGRAM_SCORECARD_CHAT_ID=\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                cfg = TelegramConfig.from_env(env_path, require_chat_id=True)
                self.assertEqual(cfg.scorecard_chat_ids, [])

    def test_store_get_multi_day_summary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = MetricsStore(Path(td) / "test.db")
            base = {
                "all_connected": 100,
                "human_spoken": 50,
                "silent_calls": 30,
                "voicemail_calls": 20,
                "engaged_calls": 35,
                "lt10s_calls": 20,
                "agreed": 5,
                "cbo_triggered": 5,
                "booked": 4,
                "cbo_perm_fail": 1,
                "gpp_missing_circle": 0,
                "crm_400_fail": 0,
                "uniq_tool_total": 100,
                "uniq_tool_failed": 1,
                "perf_well_human": 45,
                "hard_halluc": 1,
                "halluc_links": 0,
                "wa_overpromises": 0,
                "stt_errors": 1,
                "llm_timeouts": 1,
                "disp_errors": 0,
                "p50_llm_ms": 1500.0,
                "p95_llm_ms": 2000.0,
                "p50_ttft_ms": 1000.0,
                "p50_stt_ms": 200.0,
                "p95_stt_ms": 400.0,
                "p50_tts_ttfb_ms": 150.0,
                "p50_v2v_ms": 1600.0,
                "p95_v2v_ms": 2500.0,
                "cost_usd": 0.1,
                "sample_traces": {},
            }
            store.upsert_hour({**base, "date_ist": "2026-12-31", "hour_ist": 10}, [], [])
            store.upsert_hour({**base, "date_ist": "2027-01-01", "hour_ist": 15}, [], [])
            store.upsert_hour({**base, "date_ist": "2027-01-02", "hour_ist": 11}, [], [])
            # Hour 14 on 2027-01-02 should be excluded when through_hour_ist=11
            store.upsert_hour({**base, "date_ist": "2027-01-02", "hour_ist": 14}, [], [])

            agg = store.get_multi_day_summary("2027-01-02", through_hour_ist=11, num_days=3)
            self.assertEqual(agg["start_date_ist"], "2026-12-31")
            self.assertEqual(agg["end_date_ist"], "2027-01-02")
            self.assertEqual(agg["all_connected"], 300)
            self.assertEqual(agg["human_spoken"], 150)
            self.assertEqual(agg["booked"], 12)
            self.assertEqual(agg["hard_halluc"], 3)
            self.assertEqual(agg["stt_errors"], 3)
            self.assertEqual(agg["llm_timeouts"], 3)


if __name__ == "__main__":
    unittest.main()
