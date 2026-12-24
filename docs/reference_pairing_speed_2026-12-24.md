> **Status: reference.** Built 2026-12-24: pooling several linked reference ROIs (`analysis/reference_pairing._pool_into`) from
> per-reference sums in one sparse product, ~3-5x faster than sample by sample; means bit for bit equal on real data, pooled standard
> deviations within 5e-12 (relative).

# Reference pairing speed (2026-12-24)

## What was slow

The maintainer reported a start-up that read "scan results" for more than 4 minutes on the LbL OME-Zarr session
(`images_1144x865_1973x27_c88FZ_u16.ome.zarr`, session `2026-12-23_163051`: 1,973 cubes x 3,754 ROIs, `scan.h5` 1.5 GB).
The log (`analysis.scan_loaded`, `analysis.scan_paired`) showed:

| start-up | reading scan.h5 | pairing |
|---|---|---|
| 2026-12-24 21:53 (schema 1.2) | 32 s | 211 s |
| 2026-12-24 20:02 | 53 s | 431 s |
| 2026-12-24 18:10 | 34 s | 142 s |
| 2026-12-23 (schema 1.1, 2,921 cubes) | 23-37 s | 424-533 s |

So the read was not the problem (and not changed by the smaller file format): the **pairing** was. In this session each of the
1,996 sample ROIs is linked to 4-16 reference ROIs (stripes, "Within radius"; 1,036 samples have 14). Pairing pooled them sample by
sample: for each sample, gather its references' columns over every cube and wavelength and compute within- plus between-region sums of
squares, about 1.2e9 cells with several temporaries each, on every load and after every scan. The pairing's CPU time in the app
(~200 s) was ~3x what the same code took in a script, because the app held 10.8 GB with 3.4 GB free (memory pressure; see
`scan_results_memory_design_2026-12-23.md`).

## Tried and dropped

All samples with the same number of references pooled at once, in blocks of cubes: bit-identical but not faster (6.2 s vs 3.8 s on
100 cubes). The cost is the arithmetic, not the scattered reads.

## What is built

Per reference ROI, three sums once: `n`, `n m`, `(n - 1) s^2 + n m^2`; per sample, those added up over its references by one sparse
matrix product (samples x reference ROIs, `scipy.sparse`), a block of cubes at a time (`_POOL_BLOCK_CELLS`, ~32 MB per gathered
array). Then `M = sum(n m) / N` and `(N - 1) S^2 = sum(...) - N M^2` (clamped at 0). Counts and the "every reference scanned" check
go through the same product (whole numbers: exact).

## Before / after on real data

Committed code (sample by sample) against the new code on the session above, three slices of 100 cubes (start, middle, end), read
only, with the app open:

| cubes | old | new | means | std (pooled side) | counts, completeness, NaN places |
|---|---|---|---|---|---|
| 0-99 | 15.0 s (cold) | 3.0 s | 100 % bit-equal | max rel. diff 5.0e-12 | identical |
| 900-999 | 4.9 s | 1.2 s | 100 % bit-equal | 4.5e-12 | identical |
| 1873-1972 | 4.3 s | 1.3 s | 100 % bit-equal | 4.1e-12 | identical |

The stored numbers themselves are float32 (relative rounding ~6e-8), so the standard deviation difference is ~10,000x below what the
file can hold. Spectra and Sensorgram values come from the means (unchanged); the standard deviation only feeds uncertainty columns.

Test: `tests/unit/test_lspri_reference_pairing.py` `ManySamplesSummedTests` holds the summed form to the sample-by-sample form (kept in
the test) on 70 samples with 2-16 references, empty and one-pixel regions, NaN, unscanned cubes and several cube blocks.

Not done: the whole-file timing in the app with the app closed (expected ~1 min instead of 2.5-9 min in the app, less once the scan
results no longer sit in memory whole).
