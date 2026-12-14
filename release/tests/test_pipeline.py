"""Tests for .github/workflows/pipeline.yml's job graph (docs/release.md#the-pipeline): what gates a
release's `publish`, and that `ci` waits for and judges every job.

Standard library only, so the workflow is read with a small reader of its job headers, which fails
on any shape it does not know rather than guess.

    python3 -I -m unittest discover -s release/tests -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
PIPELINE = ROOT / ".github" / "workflows" / "pipeline.yml"

# What a release ships or is checked by: `publish` must wait for each, so nothing goes out while one
# failed or was skipped, and `ci` must judge each. image-boot is the boot test of the image the
# release publishes (docs/image.md#the-boot-test).
GATES = {"checks", "emulators", "repo", "image", "image-boot"}


def jobs(text: str) -> dict[str, dict[str, str]]:
    """Each job's name -> its top-level keys' raw values (a flow list may span lines)."""
    body = text.split("\njobs:\n", 1)[1]
    found: dict[str, dict[str, str]] = {}
    job, key = None, None
    for line in body.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        header = re.fullmatch(r"  ([a-z][a-z0-9-]*):\s*", line)
        if header:
            job, key = header.group(1), None
            found[job] = {}
            continue
        if not line.startswith("  "):
            break  # the end of `jobs:`
        field = re.fullmatch(r"    ([a-z][a-z0-9-]*):(.*)", line)
        if field and job:
            key = field.group(1)
            found[job][key] = field.group(2).strip()
        elif job and key and line.startswith("      ") and found[job][key].startswith("[") \
                and not found[job][key].endswith("]"):
            found[job][key] += " " + line.strip()
    return found


def needs(job: dict[str, str]) -> set[str]:
    raw = job.get("needs", "")
    if raw.startswith("["):
        if not raw.endswith("]"):
            raise ValueError(f"needs is not a closed flow list: {raw!r}")
        return {n.strip() for n in raw[1:-1].split(",") if n.strip()}
    return {raw} if raw else set()


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = PIPELINE.read_text()
        cls.jobs = jobs(cls.text)

    def test_the_reader_sees_the_graph(self) -> None:
        self.assertGreater(len(self.jobs), 10)
        self.assertEqual(needs(self.jobs["image-boot"]), {"plan", "image"})

    def test_publish_waits_for_every_gate(self) -> None:
        self.assertLessEqual(GATES, needs(self.jobs["publish"]))

    def test_ci_waits_for_every_job(self) -> None:
        self.assertEqual(needs(self.jobs["ci"]), set(self.jobs) - {"ci"})

    def test_ci_judges_every_job_it_waits_for(self) -> None:
        script = self.text.split("\n  ci:\n", 1)[1]
        for job in needs(self.jobs["ci"]):
            with self.subTest(job):
                self.assertRegex(script, rf"\n\s+want {re.escape(job)} ")

    def test_a_missing_gate_is_seen(self) -> None:
        text = self.text.replace("needs: [plan, checks, repo, image, image-boot, emulators]",
                                 "needs: [plan, checks, repo, image, emulators]")
        self.assertNotEqual(text, self.text)
        self.assertFalse(GATES <= needs(jobs(text)["publish"]))


if __name__ == "__main__":
    unittest.main()
