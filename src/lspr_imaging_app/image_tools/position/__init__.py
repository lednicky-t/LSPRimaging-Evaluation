"""Position check engine: where each frame sits against the reference (plan: `docs/position_correction_plan_2026-12-05.md`). Pure numpy / OpenCV, no Qt.

`engine` is the entry point; `tile` is the pixel maths of one patch, `rigid` the shift + rotation fit over the patches.
"""
