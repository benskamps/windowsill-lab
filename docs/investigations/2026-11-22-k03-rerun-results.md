# K03 rerun with controls — results (2026-11-22)

**Verdict: INCONCLUSIVE.** Daido vs Hong is **not adjudicated**, and could not be by
this instrument under any outcome (stated before running in
`docs/preregistrations/2026-11-22-k03-controls.md`, criteria sha `c898c612…`).
The raw evidence is `evidence/k03-2026-11-22/verdict.json`; this page only
restates it in words so it can be found by people and by Ember's shelf.

## The question, as Ember asked it

"Daido vs Hong: is the susceptibility exponent asymmetric across K_c?"

## Why this pass cannot answer it

Daido's and Hong et al.'s competing exponents are **fluctuation** exponents
(how N·Var(r) grows near K_c). K03's bench measures the **field response**
(how far the order parameter moves under a small push). The lab's rival guard
refuses to compare the two, and it did refuse (negative control passed).

## What was measured (N = 2000, seed 1122, CPU-only)

| control | result |
|---|---|
| fit pipeline recovers planted exponents 1/4 and 1 | pass (within 0.011) |
| flat input invents no exponent | pass (γ = 0.023) |
| rival guard refuses response-vs-fluctuation comparison | pass |
| every linear column within [0.80, 1.20] of exact theory | pass (0.84–0.98) |
| tail clip 100γ vs 40γ moves nothing (above K_c) | pass (< 0.3 %) |
| tail clip, below K_c | VOID (both columns refused) |
| N<r²> at K = 0 equals 1 | pass (1.025) |

- **Above K_c:** response exponent γ = **1.066 ± 0.019** from 6 of 7 columns,
  matching exact theory's effective 1.104 on the same grid (theory's exponent is
  1; the grid's (1+ε) factor lifts the fitted value). High confidence.
- **Below K_c:** **not measured.** Only 2 of 7 columns passed the linearity gate
  (4 needed). Same failure as the 2026-08-15 and 2026-08-23 runs. Untested
  guess: at N = 2000 the push needed for a linear response is about the size of
  the natural 1/√N jitter.

The exploratory fluctuation fits in `verdict.json` are reported and **not
graded**; no Daido-vs-Hong claim is drawn from them.

## What it would take to actually answer Ember's question

1. A direct fluctuation measurement (N·Var_t(r)) graded against a known-answer
   control, instead of field response.
2. Larger N (so the below-K_c linear window opens up), or a different push
   schedule below K_c.

Both are a separate night's work.
