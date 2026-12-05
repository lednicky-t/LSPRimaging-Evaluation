"""Image motion: how far the sample moved in each frame (plan: `docs/motion_following_plan_2026-12-05.md`). Pure numpy / OpenCV, no Qt.

`engine` is the entry point; `tile` is the pixel maths of one patch, `rigid` the shift + rotation fit over the patches.
"""
