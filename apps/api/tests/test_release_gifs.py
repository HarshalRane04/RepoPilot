from __future__ import annotations

from pathlib import Path

import pytest

from scripts.release_gifs import FLOWS, ReleaseGifBuilder, render_markdown, write_outputs


def write_flow_inputs(root: Path) -> None:
    artifact_dir = root / "Docs/assets/walkthrough"
    artifact_dir.mkdir(parents=True)
    for flow in FLOWS:
        for input_name in flow.inputs:
            path = artifact_dir / input_name
            path.write_bytes(b"png")


def make_builder(root: Path) -> ReleaseGifBuilder:
    return ReleaseGifBuilder(
        root=root,
        artifact_dir=root / "Docs/release-artifacts",
        stamp="2026-06-03",
        frame_duration_seconds=1.6,
        width=960,
        ffmpeg_bin="ffmpeg",
    )


def test_release_gif_builder_reports_missing_inputs(tmp_path: Path) -> None:
    builder = make_builder(tmp_path)

    missing = builder.missing_inputs()

    assert "Docs/assets/walkthrough/plan.png" in missing
    with pytest.raises(FileNotFoundError):
        builder.build(dry_run=True)


def test_release_gif_builder_plans_expected_artifacts(tmp_path: Path) -> None:
    write_flow_inputs(tmp_path)
    builder = make_builder(tmp_path)

    artifacts = builder.build(dry_run=True)
    markdown = render_markdown(artifacts=artifacts, root=tmp_path, stamp="2026-06-03", dry_run=True)

    assert {artifact.flow.name for artifact in artifacts} == {"pagination-walkthrough"}
    assert "Docs/release-artifacts/pagination-walkthrough-2026-06-03.gif" in markdown
    assert [p.name for p in artifacts[0].input_paths] == ["plan.png", "checks.png", "finished.png"]
    assert all(p.parent == tmp_path / "Docs/assets/walkthrough" for p in artifacts[0].input_paths)
    assert "illustration from the local walkthrough" in markdown


def test_release_gif_builder_writes_manifest_outputs(tmp_path: Path) -> None:
    write_flow_inputs(tmp_path)
    artifacts = make_builder(tmp_path).build(dry_run=True)

    write_outputs(
        artifacts=artifacts,
        root=tmp_path,
        stamp="2026-06-03",
        dry_run=True,
        json_out=tmp_path / "Docs/release-artifacts/release-gifs.json",
        md_out=tmp_path / "Docs/release-artifacts/release-gifs.md",
    )

    assert "pagination-walkthrough-2026-06-03.gif" in tmp_path.joinpath("Docs/release-artifacts/release-gifs.json").read_text(encoding="utf-8")
    assert "Walkthrough GIF" in tmp_path.joinpath("Docs/release-artifacts/release-gifs.md").read_text(encoding="utf-8")
