"""Tests for error-handling fixes found in the deep review."""

import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

import gh_pr_extract_comments
import gh_pr_metrics


def _metric(number):
    row = {f: "" for f in gh_pr_metrics.csv_manager.get_fieldnames()}
    row["pr_number"] = number
    return row


class TestUnreadableCsv:
    """An unreadable CSV is logged loudly and a copy is kept."""

    def test_write_csv_merge_logs_and_keeps_copy(self, tmp_path, caplog):
        csv_file = tmp_path / "out.csv"
        csv_file.write_text("pr_number\nnot-a-number\n", encoding="utf-8")
        manager = gh_pr_metrics.CSVManager(logger=logging.getLogger("t"))

        with mock.patch(
            "gh_pr_metrics.tempfile.gettempdir", return_value=str(tmp_path)
        ):
            with caplog.at_level(logging.ERROR):
                manager.write_csv([_metric(7)], str(csv_file), merge_mode=True)

        assert "could not be read" in caplog.text
        kept = list(tmp_path.glob("out.csv.unreadable-*"))
        assert len(kept) == 1
        assert "not-a-number" in kept[0].read_text(encoding="utf-8")
        assert 7 in manager.read_csv(str(csv_file))

    def test_read_csv_logs_error_and_returns_empty(self, tmp_path, caplog):
        csv_file = tmp_path / "bad.csv"
        csv_file.write_text("pr_number\nx\n", encoding="utf-8")
        manager = gh_pr_metrics.CSVManager(logger=logging.getLogger("t"))

        with mock.patch(
            "gh_pr_metrics.tempfile.gettempdir", return_value=str(tmp_path)
        ):
            with caplog.at_level(logging.ERROR):
                assert manager.read_csv(str(csv_file)) == {}
        assert "could not be read" in caplog.text


class TestAtomicReplace:
    def test_write_csv_overwrites_existing_file(self, tmp_path):
        csv_file = tmp_path / "out.csv"
        manager = gh_pr_metrics.CSVManager(logger=logging.getLogger("t"))
        manager.write_csv([_metric(1)], str(csv_file))
        manager.write_csv([_metric(2)], str(csv_file))
        assert list(manager.read_csv(str(csv_file))) == [2]


class TestStateBackup:
    def test_corrupt_primary_does_not_replace_good_backup(self, tmp_path):
        state_file = tmp_path / "state.yaml"
        backup = tmp_path / "state.yaml.bak"
        backup.write_text("good: 1\n", encoding="utf-8")
        state_file.write_text("a: [unclosed\n", encoding="utf-8")
        manager = gh_pr_metrics.StateManager(logger=logging.getLogger("t"))

        with mock.patch.object(manager, "_state_file", state_file):
            manager.save({"new": 2})

        assert backup.read_text(encoding="utf-8") == "good: 1\n"
        assert "new: 2" in state_file.read_text(encoding="utf-8")


class TestLoadConfig:
    def test_non_mapping_root_raises_value_error_naming_path(self, tmp_path):
        cfg = tmp_path / "c.yaml"
        cfg.write_text("- a\n- b\n", encoding="utf-8")
        with pytest.raises(ValueError, match="c.yaml"):
            gh_pr_metrics.load_config(str(cfg))

    def test_empty_ai_bots_section_uses_defaults(self, tmp_path):
        cfg = tmp_path / "c.yaml"
        cfg.write_text("ai_bots:\n", encoding="utf-8")
        assert gh_pr_metrics.load_config(str(cfg)).always_ai_bots == []

    def test_output_pattern_message_has_single_braces(self, tmp_path):
        cfg = tmp_path / "c.yaml"
        cfg.write_text("output_pattern: fixed.csv\n", encoding="utf-8")
        with pytest.raises(ValueError, match=r"\{owner\} and/or \{repo\}"):
            gh_pr_metrics.load_config(str(cfg))


class TestParseTimestamp:
    def test_unix_timestamp_is_exact_utc(self):
        assert gh_pr_metrics.parse_timestamp("1700000000") == datetime(
            2023, 11, 14, 22, 13, 20, tzinfo=timezone.utc
        )


class TestMainErrors:
    def _run(self, args, default_config):
        with mock.patch.object(sys, "argv", ["gh-pr-metrics", *args]):
            with mock.patch("gh_pr_metrics.load_config", return_value=default_config):
                return gh_pr_metrics.main()

    def test_invalid_start_returns_error(self, default_config, requests_mock):
        assert (
            self._run(
                ["--owner", "o", "--repo", "r", "--start", "not-a-date"],
                default_config,
            )
            == gh_pr_metrics.EXIT_ERROR
        )

    def test_corrupt_state_and_backup_returns_error(
        self, default_config, tmp_path, isolate_state_file
    ):
        isolate_state_file.write_text("a: [unclosed\n", encoding="utf-8")
        assert (
            self._run(["--owner", "o", "--repo", "r", "--update"], default_config)
            == gh_pr_metrics.EXIT_ERROR
        )


class TestExtractCommentsNullUser:
    def test_null_user_does_not_crash(self):
        client = mock.Mock()
        client.fetch_single_pr.return_value = {
            "number": 1,
            "title": "t",
            "user": None,
            "state": "open",
            "created_at": "2024-01-01T00:00:00Z",
            "updated_at": "2024-01-01T00:00:00Z",
            "html_url": "u",
            "comments_url": "c",
            "review_comments_url": "r",
        }
        client.fetch_issue_comments.return_value = [{"id": 1, "user": None}]
        client.fetch_review_comments.return_value = [{"id": 2, "user": None}]
        client.fetch_reviews.return_value = [{"id": 3, "user": None}]

        data = gh_pr_extract_comments.fetch_pr_details(client, "o", "r", 1)

        assert data["author"] is None
        assert data["issue_comments"][0]["user"] is None
        assert data["reviews"][0]["user_type"] is None


def test_conftest_isolates_extract_comments_state_file():
    assert Path(gh_pr_extract_comments.STATE_FILE).parent != Path.home().parent / (
        "never"
    )
    assert "test_state.yaml" in str(gh_pr_extract_comments.STATE_FILE)


class TestKeepUnreadableCsvSafeCopy:
    def test_second_copy_in_same_second_does_not_overwrite(self, tmp_path):
        csv_file = tmp_path / "out.csv"
        csv_file.write_text("first", encoding="utf-8")
        with mock.patch(
            "gh_pr_metrics.tempfile.gettempdir", return_value=str(tmp_path)
        ):
            gh_pr_metrics.keep_unreadable_csv(str(csv_file), ValueError("x"), None)
            csv_file.write_text("second", encoding="utf-8")
            gh_pr_metrics.keep_unreadable_csv(str(csv_file), ValueError("x"), None)
        kept = sorted(
            p.read_text(encoding="utf-8") for p in tmp_path.glob("out.csv.unreadable-*")
        )
        assert kept == ["first", "second"]
