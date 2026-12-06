"""Image corrections: the one place a frame's spatial transform comes from (2026-12-06, maintainer approved).

`CorrectionsModule` composes the chromatic correction (per wavelength, `image_tools/chromatic/`) with the optional position correction (per cube,
`position_table.PositionTable`, made from a position check). Plan and measurements: `docs/corrections_unification_plan_2026-12-06.md`.
"""
