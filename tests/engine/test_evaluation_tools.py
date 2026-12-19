"""Regression tests for isolated benchmarking and private dataset inventory tools."""

import json
import runpy
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import onnxruntime as ort
import pytest
from engine.pipeline.models import BirdAnalysis, BoundingBox, Keypoint, PoseInfo, QualityScores
from evals import report, run_eval
from scripts import benchmark_full, benchmark_iqa

ROOT = Path(__file__).resolve().parents[2]


def test_strict_inventory_requires_a_baseline_per_image(tmp_path: Path, capsys) -> None:
    dataset, golden = tmp_path / "photos", tmp_path / "golden"
    dataset.mkdir()
    golden.mkdir()
    for name in ("same.jpg", "same.CR3", "extra.webp", "image.PEF", "other.srw", "last.bmp"):
        (dataset / name).touch()
    for name in ("same", "extra", "image", "other", "last"):
        (golden / f"{name}.json").write_text("{}")
    args = [
        "--dataset",
        str(dataset),
        "--golden",
        str(golden),
        "--pipeline-version",
        "test",
        "--strict",
    ]
    assert run_eval.main(args) == 1
    manifest = json.loads(capsys.readouterr().out)
    assert manifest["missing_golden"] == ["same.CR3", "same.jpg"]
    assert manifest["orphan_golden"] == ["same"]
    assert manifest["metrics"]["matched_count"] == 4
    assert manifest["metrics"]["image_count"] == 6
    (golden / "same.json").rename(golden / "same.CR3.json")
    (golden / "same.jpg.json").write_text("not JSON")
    assert run_eval.main(args) == 1
    assert json.loads(capsys.readouterr().out)["invalid_golden"] == ["same.jpg"]
    (golden / "same.jpg.json").write_text("{}")
    assert run_eval.main(args) == 0
    assert json.loads(capsys.readouterr().out)["metrics"]["matched_count"] == 6
    with pytest.raises(SystemExit):
        run_eval.main([*args, "--output", str(dataset / "same.jpg")])
    linked = tmp_path / "linked.json"
    linked.hardlink_to(dataset / "same.jpg")
    with pytest.raises(SystemExit):
        run_eval.main([*args, "--output", str(linked)])
    assert (dataset / "same.jpg").read_bytes() == b""


def test_metrics_only_compare_shared_finite_numbers() -> None:
    result = report.compare(
        {"metrics": {"numeric": 3, "skipped": False, "old": 100}},
        {"metrics": {"numeric": 5, "new": 1, "inf": float("inf")}},
    )
    assert result["metric_deltas"] == {
        "numeric": {"base": 3, "candidate": 5, "delta": 2},
        "old": {"base": 100, "candidate": None, "delta": None},
        "new": {"base": None, "candidate": 1, "delta": None},
    }


def test_source_inventory_rejects_added_files_and_writes_under_root(tmp_path: Path) -> None:
    photos = tmp_path / "photos"
    photos.mkdir()
    source = photos / "fixture.jpg"
    source.write_bytes(b"original")
    args = [sys.executable, ROOT / "scripts/verify-photo-sources.py", photos, "--inventory"]
    assert subprocess.run([*args, source], capture_output=True).returncode
    linked = tmp_path / "linked.json"
    linked.hardlink_to(source)
    assert subprocess.run([*args, linked], capture_output=True).returncode
    assert source.read_bytes() == b"original"
    baseline = tmp_path / "baseline.json"
    subprocess.run([*args, baseline], check=True)
    subprocess.run([*args, baseline, "--verify"], check=True)
    (photos / "unexpected.xmp").touch()
    result = subprocess.run([*args, baseline, "--verify"], capture_output=True)
    assert result.returncode and b"file list changed" in result.stderr


def test_iqa_read_only_query_and_dual_crop(tmp_path: Path, monkeypatch) -> None:
    database = tmp_path / "sample #db.sqlite"
    root = tmp_path / "鸟_%"
    with pytest.raises(sqlite3.OperationalError):
        benchmark_iqa.read_results(database, root)
    assert not database.exists()
    result = json.dumps({"best": {"bbox": {"x1": 40, "y1": 40, "x2": 60, "y2": 60}}})
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""
            CREATE TABLE photos (id INTEGER, file_path TEXT);
            CREATE TABLE analysis_results (photo_id INTEGER, result_json TEXT, is_active INTEGER);
        """)
        for i, folder in enumerate((root, tmp_path / "鸟_%x", tmp_path / "鸟1", root)):
            db.execute("INSERT INTO photos VALUES (?, ?)", (i, str(folder / "test.jpg")))
            db.execute("INSERT INTO analysis_results VALUES (?, ?, ?)", (i, result, int(i != 3)))
        db.commit()
    assessor = Mock()
    assessor.assess.return_value = QualityScores(clipiqa=0.5, hyperiqa=0.5, combined=0.5)
    monkeypatch.setattr(benchmark_iqa, "load_iqa", lambda: assessor)
    monkeypatch.setattr(benchmark_iqa, "load_image_u8", lambda _: np.zeros((100, 100, 3), np.uint8))
    benchmark_iqa.main(database, root)
    first, second = assessor.assess.call_args_list
    assert first.args[0] is second.kwargs["technical_crop"]
    assert second.kwargs["semantic_crop"].shape[0] > second.kwargs["technical_crop"].shape[0]


def test_full_benchmark_reselects_primary_bird_after_pose_adjustment() -> None:
    point = Keypoint(x=1, y=1, confidence=1)
    pose = PoseInfo(
        bill=point,
        crown=point,
        nape=point,
        left_eye=point,
        right_eye=point,
        head_visible=False,
        eye_visible=False,
    )
    large = BirdAnalysis(
        bbox=BoundingBox(x1=0, y1=0, x2=500, y2=500, confidence=1),
        grade="record",
        quality=QualityScores(clipiqa=0.9, hyperiqa=0.9, combined=0.9),
        pose=pose,
    )
    small = BirdAnalysis(
        bbox=BoundingBox(x1=0, y1=0, x2=50, y2=50, confidence=1),
        grade="usable",
        quality=QualityScores(clipiqa=0.5, hyperiqa=0.5, combined=0.5),
        pose=pose.model_copy(
            update={"head_visible": True, "eye_visible": True, "posture": "flying"}
        ),
    )
    thresholds = (0.45, 0.60, 0.75)
    assert benchmark_full.compare_grades([large, small], thresholds) == ("select", "usable")
    assert benchmark_full.compare_grades([], thresholds) == ("no_bird", "no_bird")


@pytest.mark.parametrize("fallback", [True, False])
def test_windows_validation_rejects_cpu_fallback_or_nonfinite_output(
    tmp_path: Path, monkeypatch, fallback: bool
) -> None:
    main = runpy.run_path(str(ROOT / "scripts/benchmark-windows.py"))["main"]
    providers = ["DmlExecutionProvider", "CPUExecutionProvider"]
    monkeypatch.setattr(ort, "get_available_providers", lambda: providers)
    monkeypatch.setattr(sys, "argv", ["benchmark", "--output", str(tmp_path / "report.json")])
    session = Mock()
    session.get_providers.return_value = providers[1:] if fallback else providers
    session.get_inputs.return_value = [SimpleNamespace(name="input", shape=[1, 3, 8, 8])]
    output = np.zeros((1, 1, 6))
    if not fallback:
        output[0, 0, 4] = np.nan  # would be filtered out by the YOLO confidence mask
    session.run.return_value = [output]
    monkeypatch.setitem(main.__globals__, "create_session", Mock(return_value=session))
    with pytest.raises(RuntimeError, match="fell back" if fallback else "non-finite"):
        main()
    assert not (tmp_path / "report.json").exists()


async def test_library_fixture_sql_and_payload_agree_with_production_ranking(
    tmp_path: Path,
) -> None:
    from engine.pipeline.manager import _select_best_detection
    from engine.pipeline.models import PipelineResult
    from scripts.benchmark_library_backend import _seed

    await _seed(tmp_path, 42)
    with closing(sqlite3.connect(tmp_path / "plumelens.db")) as db:
        rows = db.execute(
            "SELECT result_json, quality_score, grade, species FROM analysis_results "
            "WHERE bird_count > 1"
        ).fetchall()
    assert len(rows) == 4
    for payload, score, grade, species in rows:
        result = PipelineResult.model_validate_json(payload)
        best = _select_best_detection(result.detections)
        assert best and best == result.best
        assert (score, grade, species) == (best.quality.combined, best.grade.value, best.species)
