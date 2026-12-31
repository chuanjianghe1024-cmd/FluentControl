"""Offline tests for monthly windows and candidate-specific acceptance."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_publish_release import release


class BatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "docs").mkdir()
        self.tag = "v0.3.500-snap"
        self.manifest = dict(sourceCommit="a" * 40, runId=42, notes="docs/features.md")
        for name in ("docs/release-plan.md", "CHANGELOG.md"):
            (self.root / name).write_text(self.tag)
        (self.root / self.manifest["notes"]).write_text(
            f"# FluentControl {self.tag}\n\n## 中文\n\n读数\n\n## English\n\nReadings\n", encoding="utf-8")
        self.batch = dict(windowsTag=self.tag, sourceCommit="a" * 40, runId=42, confirmed=True,
                          scope="Gateway", confirmation="Owner reviewed build 42", localVerification="Read back 65%")
        self.ledger = {"2027-01": {"2": self.batch}}
        self.previous = dict(tag_name="older", published_at="2026-12-31T15:59:59Z", draft=False)

    def check(self, *pages):
        (self.root / "docs/release-batches.json").write_text(json.dumps(self.ledger))
        with patch.object(release, "ROOT", self.root), patch.object(release, "datetime", wraps=datetime) as clock, \
             patch.object(release, "api", side_effect=pages):
            clock.now.side_effect = lambda tz: datetime(2026, 12, 31, 16, tzinfo=timezone.utc).astimezone(tz)
            release.check_batch(self.manifest, self.tag, "repos/owner/repo")

    def test_timezone_and_drafts(self):
        self.check([self.previous, dict(draft=True)])
        first = dict(self.previous, published_at="2026-12-31T16:00:00Z")
        self.ledger["2027-01"]["1"] = {"windowsTag": "older"}
        self.check([first])
        with self.assertRaisesRegex(ValueError, "limit"):
            self.check([self.previous] * 100, [first, dict(first, tag_name="extra")])

    def test_requires_actual_plan_and_current_month(self):
        with self.assertRaisesRegex(ValueError, "Reconcile"):
            self.check([dict(self.previous, published_at="2027-01-02T00:00:00Z")])
        self.ledger["2027-01"]["3"] = self.batch
        with self.assertRaisesRegex(ValueError, "slots"):
            self.check([])
        self.ledger.clear()
        with self.assertRaisesRegex(ValueError, "Schedule"):
            self.check([])

    def test_acceptance_is_bound_to_the_specific_candidate(self):
        for key, value in (("sourceCommit", "b" * 40), ("runId", 43), ("confirmed", False),
                           ("confirmation", " "), ("localVerification", ""), ("scope", "")):
            with self.subTest(key=key), patch.dict(self.batch, {key: value}), self.assertRaises(ValueError):
                self.check([])

    def test_require_feature_notes_and_changelog(self):
        (self.root / "CHANGELOG.md").write_text("old")
        with self.assertRaisesRegex(ValueError, "CHANGELOG"):
            self.check([])
        (self.root / self.manifest["notes"]).write_text("## English")
        with self.assertRaisesRegex(ValueError, "bilingual"):
            self.check([])
