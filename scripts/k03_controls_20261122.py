"""K03 rerun + controls, 2026-11-22 (Loam, on Ben's yes).

Reruns the K03 two-branch linear-response measurement exactly as shipped
(``lab.k03.run_k03``, defaults, new seed) and wraps it in the controls the box's
evidence standard asks for. Pass criteria live in ``PREDECLARED`` below; its
sha256 is printed by ``--part hash`` and recorded in
``docs/preregistrations/2026-11-22-k03-controls.md``, committed before any part
ran. A criterion found wrong afterwards is reported as wrong, never moved.

Parts (each writes ``evidence/k03-2026-11-22/<part>.json``):

  pipeline  fit-pipeline controls on synthetic chi (seconds)
  guard     the rival/observable guard must refuse this bench (instant)
  main      the K03 measurement itself, N=2000, seed 1122 (~1 h CPU)
  clip      negative control: 4 columns at tail clip 40 gamma vs 100 gamma
  fluct     EXPLORATORY: N<r^2>, N Var(r) at h=0, plus a K=0 known answer
  grade     apply PREDECLARED to the parts on disk -> verdict.json

CPU only (NumPy); no GPU is touched, so gpubench.py does not apply.
Run each part under ``bounded``:  PYTHONPATH=src bounded python3 scripts/k03_controls_20261122.py --part main
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np

from lab import k03, kuramoto, rivals

OUT = Path(__file__).resolve().parent.parent / "evidence" / "k03-2026-11-22"

PREDECLARED = {
    "id": "k03-controls-2026-11-22",
    "main": {"seed": 1122, "runner": "lab.k03.run_k03 with module defaults"},
    "theory": {
        "what": "exact infinite-N linear response of the Lorentzian Kuramoto "
                "model (Ott-Antonsen self-consistency), K_c = 2 gamma",
        "above": "chi_th = gamma / (K (K - K_c))  (longitudinal d<r>/dh)",
        "below": "chi_th = 1 / (K_c - K)          (d<cos theta>/dh)",
        "true_exponent_both_branches": 1.0,
    },
    "positive_control_response": {
        "column_ratio_band": [0.80, 1.20],
        "rule": "every gate-passed column of the main run has chi/chi_th in "
                "the band; each MEASURED branch exponent is within "
                "max(0.10, 3*stderr) of the theory curve's effective exponent "
                "fitted by the same branch_exponent over the same surviving eps",
        "note": "band chosen after seeing the 2026-08-23 receipt "
                "(ratios 0.88-1.02); it is a sanity band, not tuned to seed 1122",
    },
    "positive_control_pipeline": {
        "synthetic": "chi = 3 eps^-g, g in {0.25, 1.0}, 3% lognormal noise, "
                     "7-point grid 0.02..0.32, rng seed 7",
        "tolerance": 0.05,
    },
    "negative_control_pipeline": {
        "synthetic": "chi = 3 * (3% lognormal noise), no divergence",
        "rule": "|fitted gamma| <= 0.05 (the fit must not invent an exponent)",
    },
    "negative_control_guard": {
        "rule": "rivals.discriminates_on([DAIDO, HONG], 'gamma_prime', "
                "instrument_for('gamma_prime')) raises ValueError",
    },
    "negative_control_clip": {
        "columns": "eps in {0.08, 0.32} on both branches, seed 1122, "
                   "h ladder = 0.02/chi_th * {0,1/3,2/3,1}, module T_BURN/T_MEASURE",
        "clips": [40.0, 100.0],
        "rule": "for each column passing the gate at BOTH clips, "
                "|chi(100)/chi(40) - 1| <= 0.05; a column refused at either "
                "clip is VOID, not pass",
    },
    "exploratory_fluctuation": {
        "observables": ["N<r^2>", "N Var_t(r)", "<r>"],
        "couplings": "K = 0 plus K_c(1 -/+ eps) on the 7-point grid, h = 0",
        "known_answer": "K = 0: N<r^2> in [0.85, 1.15] (independent rotors)",
        "status": "REPORTED, NOT GRADED. No Daido-vs-Hong claim may be made "
                  "from it in this pass (no known-answer control at K != 0, "
                  "Lorentzian not Gaussian, tail clip, finite T averaging)",
    },
    "verdict_rules": {
        "response_symmetric": "both branches measured AND both pass the "
                              "response positive control",
        "response_inconclusive": "either branch refused by the linearity gate "
                                 "(fewer than 4 columns) OR any control fails",
        "daido_vs_hong": "NOT ADJUDICATED by this instrument under any "
                         "outcome: both published pairs are fluctuation "
                         "exponents and this bench measures field response",
    },
}


def predeclared_sha() -> str:
    blob = json.dumps(PREDECLARED, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def chi_theory(K, gamma=kuramoto.GAMMA):
    K = np.asarray(K, dtype=np.float64)
    k_c = 2.0 * gamma
    return np.where(K > k_c, gamma / (K * (K - k_c)), 1.0 / (k_c - K))


def _save(name: str, obj: dict) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    obj = {"predeclared_sha256": predeclared_sha(), **obj}
    p = OUT / f"{name}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=float) + "\n")
    tmp.replace(p)
    return p


def part_pipeline() -> dict:
    rng = np.random.default_rng(7)
    eps = k03.eps_grid()
    rows = []
    for g in (0.25, 1.0):
        chi = 3.0 * eps ** (-g) * np.exp(rng.normal(0, 0.03, eps.size))
        fit = k03.branch_exponent(eps, chi)
        rows.append({"true": g, "fit": fit,
                     "pass": abs(fit["gamma"] - g) <= 0.05})
    flat = 3.0 * np.exp(rng.normal(0, 0.03, eps.size))
    ffit = k03.branch_exponent(eps, flat)
    return {"positive": rows,
            "negative": {"fit": ffit, "pass": abs(ffit["gamma"]) <= 0.05}}


def part_guard() -> dict:
    inst = k03.instrument_for("gamma_prime")
    try:
        rec = rivals.discriminates_on([k03.DAIDO, k03.HONG], "gamma_prime", inst)
        return {"instrument": inst, "raised": False, "record": rec, "pass": False}
    except ValueError as e:
        return {"instrument": inst, "raised": True, "message": str(e), "pass": True}


def part_main() -> dict:
    seed = PREDECLARED["main"]["seed"]
    res = k03.run_k03(seed=seed)
    report = k03.to_report(res)
    from lab import checks
    ok, detail = checks.check_k03(report)
    return {"report": report, "check_k03": {"ok": ok, "detail": detail}}


def _ladder_columns(K: np.ndarray, clip: float, seed: int) -> list:
    h_max = 0.02 / chi_theory(K)
    fracs = np.arange(4) / 3.0
    gK = np.tile(K, 4)
    gh = np.concatenate([h_max * f for f in fracs])
    orig = k03.lorentzian_frequencies
    k03.lorentzian_frequencies = (
        lambda n, gamma=kuramoto.GAMMA: orig(n, gamma, clip_scale=clip))
    try:
        g = k03.measure_grid(gK, gh, seed=seed)
    finally:
        k03.lorentzian_frequencies = orig
    cols = []
    for i, k in enumerate(K):
        rows = [i + j * K.size for j in range(4)]
        key = "m_mean" if k < 1.0 else "r_mean"
        obs = np.asarray([g[key][r] for r in rows])
        rec = k03.column_response(gh[rows], obs)
        rec.update({"K": float(k), "clip": clip, "h_ladder": gh[rows].tolist(),
                    "obs": obs.tolist(), "chi_th": float(chi_theory(k))})
        cols.append(rec)
    return cols


def part_clip() -> dict:
    seed = PREDECLARED["main"]["seed"]
    K = np.array([1 - 0.08, 1 - 0.32, 1 + 0.08, 1 + 0.32])
    out = {str(c): _ladder_columns(K, c, seed) for c in (40.0, 100.0)}
    return {"columns": out}


def part_fluct() -> dict:
    seed = PREDECLARED["main"]["seed"]
    eps = k03.eps_grid()
    K = np.concatenate([[0.0], 1 - eps, 1 + eps])
    n, dt = k03.N_OSCILLATORS, k03.DT
    omega = kuramoto.lorentzian_frequencies(n)
    rng = np.random.default_rng(seed)
    theta = np.repeat(rng.uniform(0, 2 * np.pi, n)[None, :], K.size, axis=0)
    kc = K[:, None]
    for _ in range(int(round(k03.T_BURN / dt))):
        theta = kuramoto.rk4_step(theta, omega, kc, dt)
    s1 = np.zeros(K.size); s2 = np.zeros(K.size); cnt = 0
    for step in range(int(round(k03.T_MEASURE / dt))):
        theta = kuramoto.rk4_step(theta, omega, kc, dt)
        if step % 10 == 0:
            r, _ = kuramoto.order_parameter(theta)
            s1 += r; s2 += r * r; cnt += 1
    m1, m2 = s1 / cnt, s2 / cnt
    rows = [{"K": float(k), "eps": (None if k == 0 else float(abs(k - 1))),
             "branch": "zero" if k == 0 else ("below" if k < 1 else "above"),
             "N_r2": float(n * b), "N_var_r": float(n * (b - a * a)),
             "r_mean": float(a)} for k, a, b in zip(K, m1, m2)]
    fits = {}
    for br in ("below", "above"):
        sel = [r for r in rows if r["branch"] == br]
        e = np.array([r["eps"] for r in sel])
        for obs in ("N_r2", "N_var_r"):
            fits[f"{br}:{obs}"] = k03.branch_exponent(e, np.array([r[obs] for r in sel]))
    return {"rows": rows, "fits": fits, "n_samples": cnt}


def part_grade() -> dict:
    P = PREDECLARED
    load = lambda n: json.loads((OUT / f"{n}.json").read_text())
    pipe, guard, main, clip, fl = (load(n) for n in
                                   ("pipeline", "guard", "main", "clip", "fluct"))
    for part in (pipe, guard, main, clip, fl):
        assert part["predeclared_sha256"] == predeclared_sha(), "criteria moved"
    rep = main["report"]
    lo, hi = P["positive_control_response"]["column_ratio_band"]
    pc = {"columns": [], "branches": {}}
    for br, cols, fit in (("below", rep["columns_below"], rep["fit_below"]),
                          ("above", rep["columns_above"], rep["fit_above"])):
        ok = [c for c in cols if c["ok"]]
        for c in ok:
            th = float(chi_theory(c["K"]))
            pc["columns"].append({"branch": br, "eps": c["eps"], "chi": c["chi"],
                                  "chi_th": th, "ratio": c["chi"] / th,
                                  "in_band": lo <= c["chi"] / th <= hi})
        if fit.get("gamma") is None:
            pc["branches"][br] = {"measured": False, "reason": fit.get("reason")}
            continue
        e = np.array([c["eps"] for c in ok])
        th_fit = k03.branch_exponent(e, chi_theory(np.array([c["K"] for c in ok])))
        tol = max(0.10, 3 * (fit.get("err") or 0))
        pc["branches"][br] = {"measured": True, "gamma": fit["gamma"],
                              "err": fit["err"], "gamma_th_eff": th_fit["gamma"],
                              "tol": tol,
                              "pass": abs(fit["gamma"] - th_fit["gamma"]) <= tol}
    cols_ok = all(c["in_band"] for c in pc["columns"])
    cc = []
    a, b = clip["columns"]["40.0"], clip["columns"]["100.0"]
    for x, y in zip(a, b):
        if not (x["ok"] and y["ok"]):
            cc.append({"K": x["K"], "status": "VOID",
                       "reasons": [x["reason"], y["reason"]]})
        else:
            r = y["chi"] / x["chi"]
            cc.append({"K": x["K"], "ratio_100_over_40": r,
                       "status": "pass" if abs(r - 1) <= 0.05 else "FAIL"})
    zero = [r for r in fl["rows"] if r["branch"] == "zero"][0]
    measured = [pc["branches"][b].get("measured") for b in ("below", "above")]
    controls = {
        "pipeline_positive": all(r["pass"] for r in pipe["positive"]),
        "pipeline_negative": pipe["negative"]["pass"],
        "guard_refuses": guard["pass"],
        "response_columns_in_band": cols_ok,
        "response_branches_match_theory": all(
            v.get("pass", True) for v in pc["branches"].values()),
        "clip_control": ("pass" if all(c["status"] == "pass" for c in cc)
                         else ("FAIL" if any(c["status"] == "FAIL" for c in cc)
                               else "partly VOID")),
        "fluct_known_answer_K0": 0.85 <= zero["N_r2"] <= 1.15,
    }
    hard = [k for k in ("pipeline_positive", "pipeline_negative", "guard_refuses",
                        "response_columns_in_band", "response_branches_match_theory")
            if not controls[k]]
    if controls["clip_control"] == "FAIL":
        hard.append("clip_control")
    if all(measured) and not hard:
        response = "symmetric: both response exponents match exact mean-field theory (1, 1)"
    else:
        response = ("INCONCLUSIVE: " +
                    ("; ".join(f"{b} branch unmeasured" for b, m in
                               zip(("below", "above"), measured) if not m)
                     or "") + ("; failed controls: " + ", ".join(hard) if hard else ""))
    return {"controls": controls, "positive_control_response": pc,
            "clip_control": cc, "fluct_K0": zero, "fluct_fits": fl["fits"],
            "response_verdict": response,
            "daido_vs_hong": P["verdict_rules"]["daido_vs_hong"],
            "check_k03": main["check_k03"]}


PARTS = {"pipeline": part_pipeline, "guard": part_guard, "main": part_main,
         "clip": part_clip, "fluct": part_fluct, "grade": part_grade}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", required=True, choices=[*PARTS, "hash"])
    ns = ap.parse_args(argv)
    if ns.part == "hash":
        print(predeclared_sha())
        return 0
    t0 = time.time()
    res = PARTS[ns.part]()
    res["wall_seconds"] = time.time() - t0
    name = "verdict" if ns.part == "grade" else ns.part
    print(f"{ns.part}: wrote {_save(name, res)} in {res['wall_seconds']:.0f}s")
    if ns.part == "grade":
        print(json.dumps({k: res[k] for k in ("controls", "response_verdict")},
                         indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
