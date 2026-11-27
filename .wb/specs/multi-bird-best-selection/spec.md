+++
capability = "multi-bird-best-selection"
modules = []
last_change_id = "chg_1a21c8c4d99_92895"

[clause_anchors]
MBBS-01 = ["tests/engine/test_pipeline/test_manager.py::test_select_best_detection_empty_and_single", "tests/engine/test_pipeline/test_manager.py::test_select_best_detection_prefers_combined_score_and_keeps_first_tie", "tests/engine/test_pipeline/test_manager.py::test_select_best_detection_prefers_grade[record-reject]", "tests/engine/test_pipeline/test_manager.py::test_select_best_detection_prefers_grade[select-usable]", "tests/engine/test_pipeline/test_manager.py::test_select_best_detection_prefers_grade[usable-record]"]
MBBS-02 = ["tests/engine/test_pipeline/test_manager.py::test_analyze_sync_selects_best_by_pose_adjusted_grade_then_score[flying-upgrade]", "tests/engine/test_pipeline/test_manager.py::test_analyze_sync_selects_best_by_pose_adjusted_grade_then_score[invisible-head-and-eye-downgrade]", "tests/engine/test_pipeline/test_manager.py::test_analyze_sync_selects_best_by_pose_adjusted_grade_then_score[same-grade]"]
MBBS-03 = ["tests/engine/test_pipeline/test_manager.py::test_analyze_sync_single_bird_preserves_adjusted_grade_and_species"]
MBBS-04 = ["tests/engine/test_pipeline/test_manager.py::test_compute_version_changes_with_best_detection_rules"]
+++

## Behavioral Invariants (MUST)
- [MBBS-01] engine/pipeline/manager.py MUST expose a dedicated helper function that selects the primary BirdAnalysis from a sequence of detections by ordering pose-adjusted final grade strictly as select > usable > record > reject first, then quality.combined descending within the same grade, breaking exact grade-and-score ties stably in favor of the earlier detection, returning the selected element reference from the input sequence (or None when empty).
- [MBBS-02] In multi-bird photos, PipelineManager._analyze_sync MUST select result.best using the final-grade-first helper after apply_pose_adjustment runs on each detection, so a bird with lower raw quality.combined whose pose-adjusted final grade is higher (including when a higher-scored bird is downgraded for invisible head/eye or when the lower-scored bird is upgraded via flying posture) overtakes the higher-scored bird as result.best, while detections sharing the same final grade still rank by quality.combined descending.
- [MBBS-03] PipelineManager._analyze_sync MUST preserve existing single-bird and zero-bird boundary behavior without altering API contracts or database schema: empty detections MUST yield bird_count == 0 and result.best is None, and a single detection MUST select that sole BirdAnalysis with its pose-adjusted grade and species fields unchanged.
- [MBBS-04] PipelineManager._compute_version MUST include an updated alg: version identifier (bumped beyond alg:v9-iqa-weights-040-060) in its rules digest hash so that pipeline_version and version_descriptor['rules_digest'] deterministically differ from the prior alg:v9-iqa-weights-040-060 identity while remaining stable across repeated calls with identical inputs.
