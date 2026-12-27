"""ux-audit refreshes stale scene PNGs and rejects stale journey frames before judging.

Pinned after a run where `screens -> audit` saw two changed screens
(`Score` and `Match Summary`), overwrote `Score` with an older journey still
(`step-07.png`) without checking staleness, left `Match Summary` with its older
scene PNG, and then failed `audit_surface` with `stale render` instead of
re-rendering the stale scene PNGs before judging.
"""

from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from team import emulator, storefront_preview, ux_audit, ux_video, vision_layout


def _png(path: Path, width: int = 16, height: int = 16) -> None:
    """Write a valid non-blank RGB PNG (3+ colours so _blank_render is False)."""
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            row.extend(((x * 17) & 0xFF, (y * 17) & 0xFF, ((x + y) * 11) & 0xFF))
        rows.append(bytes(row))
    body = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(body))
        + chunk(b"IEND", b"")
    )


def _init_project() -> Path:
    root = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True,
                   capture_output=True, text=True)
    pipeline = root / ".pipeline"
    pipeline.mkdir(parents=True)
    (root / "composeApp/src/commonMain/kotlin").mkdir(parents=True)
    score_kt = root / "composeApp/src/commonMain/kotlin/ScoreScreen.kt"
    summary_kt = root / "composeApp/src/commonMain/kotlin/MatchSummaryScreen.kt"
    score_kt.write_text("fun ScoreScreen() {}\n")
    summary_kt.write_text("fun MatchSummaryScreen() {}\n")

    (pipeline / "profile.json").write_text(json.dumps({
        "targets": [
            {"label": "Score", "path": "composeApp/src/commonMain/kotlin/ScoreScreen.kt"},
            {"label": "Match Summary", "path": "composeApp/src/commonMain/kotlin/MatchSummaryScreen.kt"},
        ],
        "motion_tokens": [],
    }))
    (pipeline / "state.json").write_text(json.dumps({"shipped": []}))

    (root / "docs").mkdir(parents=True)
    (root / "docs/storefront.json").write_text(json.dumps({
        "scenes": [
            {"id": "01_score", "surface": "Score", "composable": "ScoreScreen()"},
            {"id": "03_summary", "surface": "Match Summary", "composable": "MatchSummaryScreen()"},
        ]
    }))

    scenes_dir = pipeline / "storefront_scenes"
    _png(scenes_dir / "01_score.png")
    _png(scenes_dir / "03_summary.png")

    now = time.time()
    old = now - 3600
    os.utime(scenes_dir / "01_score.png", (old, old))
    os.utime(scenes_dir / "03_summary.png", (old, old))
    os.utime(score_kt, (now, now))
    os.utime(summary_kt, (now, now))
    return root


class StaleRenderAuditTests(unittest.TestCase):
    def setUp(self):
        self.project = _init_project()

    def tearDown(self):
        shutil.rmtree(self.project, ignore_errors=True)

    def _fake_vision(self):
        return (
            patch.object(vision_layout, "config", return_value={"model": "test-vision"}),
            patch.object(vision_layout, "_call", return_value="{}"),
            patch.object(vision_layout, "_json_block", return_value={
                "reactions": [],
                "blunders": [],
                "degraded": [],
                "polish": [],
                "premium": ["clean layout"],
                "verdict": "solid",
            }),
        )

    def test_stale_scene_pngs_are_rerendered_before_judging(self):
        calls: list[Path] = []

        def fake_render(project: Path, log=None, **_kwargs):
            calls.append(project)
            now = time.time() + 10
            for sid in ("01_score", "03_summary"):
                p = project / ".pipeline/storefront_scenes" / f"{sid}.png"
                _png(p)
                os.utime(p, (now, now))
            return {"status": "OK", "scenes": [{"id": "01_score"}, {"id": "03_summary"}]}

        c1, c2, c3 = self._fake_vision()
        with patch.object(storefront_preview, "render_previews", side_effect=fake_render), c1, c2, c3:
            res = ux_audit.run_audit(self.project, device=False)

        self.assertEqual(len(calls), 1)
        self.assertEqual(res["skipped"], [])
        self.assertEqual({r["label"] for r in res["audited"]}, {"Score", "Match Summary"})

    def test_stale_flow_still_is_ignored_and_scene_is_rerendered(self):
        # Reproduce the failure: Score has a stale flow still (step-07.png)
        # while both Score and Match Summary have stale storefront_scenes PNGs
        # and _device_still cannot capture the app.
        flow_dir = self.project / ".pipeline/ux_flows/core-score-and-save"
        flow_dir.mkdir(parents=True)
        step_png = flow_dir / "step-07.png"
        _png(step_png)
        old = time.time() - 7200
        os.utime(step_png, (old, old))
        (flow_dir / "result.json").write_text(json.dumps({
            "flow": "core-score-and-save",
            "surface": "Score",
            "stills": [str(step_png)],
        }))

        def fake_render(project: Path, log=None, **_kwargs):
            now = time.time() + 10
            for sid in ("01_score", "03_summary"):
                p = project / ".pipeline/storefront_scenes" / f"{sid}.png"
                _png(p)
                os.utime(p, (now, now))
            return {"status": "OK", "scenes": [{"id": "01_score"}, {"id": "03_summary"}]}

        c1, c2, c3 = self._fake_vision()
        with (patch.object(emulator, "require_device", return_value=("emulator-5554", False)),
              patch.object(emulator, "release_device"),
              patch.object(ux_video, "build_and_install", return_value={}),
              patch.object(ux_audit, "_device_still", return_value=None),
              patch.object(storefront_preview, "render_previews", side_effect=fake_render),
              c1, c2, c3):
            res = ux_audit.run_audit(self.project, device=True)

        self.assertEqual(res["skipped"], [])
        self.assertEqual({r["label"] for r in res["audited"]}, {"Score", "Match Summary"})
        for r in res["audited"]:
            self.assertNotIn("step-07.png", r["render"])

    def test_fresh_flow_still_is_used_without_rerendering_scenes(self):
        # Leave only Score modified; give it a fresh flow still newer than ScoreScreen.kt.
        flow_dir = self.project / ".pipeline/ux_flows/core-score-and-save"
        flow_dir.mkdir(parents=True)
        step_png = flow_dir / "step-07.png"
        _png(step_png)
        future = time.time() + 20
        os.utime(step_png, (future, future))
        (flow_dir / "result.json").write_text(json.dumps({
            "flow": "core-score-and-save",
            "surface": "Score",
            "stills": [str(step_png)],
        }))
        # Mark Match Summary as already fresh and audited so only Score runs.
        summary_png = self.project / ".pipeline/storefront_scenes/03_summary.png"
        os.utime(summary_png, (future, future))
        plan = ux_audit.plan(self.project)
        summary_row = next(r for r in plan["rows"] if r["label"] == "Match Summary")
        ux_audit.save(self.project, {
            "audit_version": ux_audit.AUDIT_VERSION,
            "rubric": ux_audit.RUBRIC,
            "surfaces": {
                "Match Summary": {
                    "label": "Match Summary",
                    "visual": summary_row["visual"],
                    "behaviour": summary_row["behaviour"],
                    "rubric": ux_audit.RUBRIC,
                    "gripes": [],
                }
            },
        })

        render_calls: list[Path] = []
        c1, c2, c3 = self._fake_vision()
        with (patch.object(emulator, "require_device", return_value=("emulator-5554", False)),
              patch.object(emulator, "release_device"),
              patch.object(ux_video, "build_and_install", return_value={}),
              patch.object(ux_audit, "_device_still", return_value=None),
              patch.object(storefront_preview, "render_previews",
                           side_effect=lambda p, **_k: render_calls.append(p) or {"status": "OK"}),
              c1, c2, c3):
            res = ux_audit.run_audit(self.project, device=True)

        self.assertEqual(render_calls, [])
        self.assertEqual(len(res["audited"]), 1)
        self.assertEqual(Path(res["audited"][0]["render"]).name, "step-07.png")

    def test_failed_rerender_still_refuses_stale_png(self):
        c1, c2, c3 = self._fake_vision()
        with patch.object(storefront_preview, "render_previews",
                          return_value={"status": "ERROR", "error": "compile failed"}), c1, c2, c3:
            res = ux_audit.run_audit(self.project, device=False)

        self.assertEqual(res["audited"], [])
        self.assertEqual(len(res["skipped"]), 2)
        for item in res["skipped"]:
            self.assertIn("stale render", item["reason"])

    def test_audit_surface_names_ux_flow_for_stale_flow_frame_even_with_unresolved_path(self):
        flow_dir = self.project / ".pipeline/ux_flows/core-score-and-save"
        flow_dir.mkdir(parents=True)
        step_png = flow_dir / "step-07.png"
        _png(step_png)
        old = time.time() - 7200
        os.utime(step_png, (old, old))
        (flow_dir / "result.json").write_text(json.dumps({
            "flow": "core-score-and-save",
            "surface": "Score",
            "stills": [str(step_png)],
        }))
        row = {
            "label": "Score",
            "scene": "01_score",
            "render": str(step_png.resolve()),
            "inputs": [str(self.project / "composeApp/src/commonMain/kotlin/ScoreScreen.kt")],
            "visual": "abc",
            "behaviour": "def",
        }
        # Pass an unresolved path variant via `..` so parent comparison relies on .resolve()
        unresolved_project = self.project / "docs" / ".."
        with self.assertRaises(SystemExit) as ctx:
            ux_audit.audit_surface(unresolved_project, row)
        self.assertIn("devteam ux-flow", str(ctx.exception))
        self.assertIn("core-score-and-save", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
