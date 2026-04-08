#!/usr/bin/env python3
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

# ----------------------------
# Defaults (ajustables por CLI)
# ----------------------------

DEFAULT_DG_PER_MIN = 0.0092

# LLM: precios por 1K tokens (input/output)
DEFAULT_LLM_PRICING = {
    "gpt-4.1-mini-2025-04-14": {"in": 0.0004, "out": 0.0016},
    "DeepSeek-V3-0324": {"in": 0.00156, "out": 0.00624},
}

# ElevenLabs (Flash/Turbo) - Defaults basados en su tabla pública.
# OJO: si tu cuenta/plan difiere, puedes sobreescribir con --plans-json.
# La página lista cuotas mensuales e "Characters included" por plan. :contentReference[oaicite:1]{index=1}
ELEVEN_PLANS = {
    # Flash / Turbo (según tabla API pricing)
    # Free y Starter: NO tienen "Additional characters" -> overage_1k=None
    #"Free":     {"fee": 0,    "included": 20_000,     "overage_1k": None, "price_per_1k": None},
    #"Starter":  {"fee": 5,    "included": 60_000,     "overage_1k": None, "price_per_1k": 0.08},
    "Creator":  {"fee": 22,   "included": 200_000,    "overage_1k": 0.15, "price_per_1k": 0.11},  # first month $11 (promo)
    "Pro":      {"fee": 99,   "included": 1_000_000,  "overage_1k": 0.12, "price_per_1k": 0.10},
    "Scale":    {"fee": 330,  "included": 4_000_000,  "overage_1k": 0.09, "price_per_1k": 0.08},
    "Business": {"fee": 1320, "included": 22_000_000, "overage_1k": 0.06, "price_per_1k": 0.06},
}
# Si quieres comparar contra "pago por uso" puro (sin cuota, sin incluidos):
DEFAULT_PAYG_TTS = {"fee": 0, "included": 0, "overage_1k": 0.11}  # tu precio actual

pd.set_option("display.float_format", "{:.2f}".format)

def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", type=str, required=True, help="Ruta a costs_global.csv")
    ap.add_argument("--experiment", type=str, default="", help="Filtra por experiment (p.ej. deepseek o gpt-4.1-mini)")
    ap.add_argument("--volumes", type=str, default="100,200,400,7000,9500,14000", help="Llamadas/mes, separado por comas")
    ap.add_argument("--sims", type=int, default=10000, help="Simulaciones bootstrap")
    ap.add_argument("--seed", type=int, default=12345, help="Semilla RNG")
    ap.add_argument("--dg-per-min", type=float, default=DEFAULT_DG_PER_MIN, help="Precio Deepgram $/min")
    ap.add_argument("--plans-json", type=str, default="", help="JSON con planes ElevenLabs (sobrescribe defaults)")
    ap.add_argument("--add-payg", action="store_true", help="Añade plan PAYG (sin cuota) al ranking")
    ap.add_argument("--out", type=str, default="", help="Ruta para guardar resumen en CSV (opcional)")
    return ap.parse_args()


def describe(series: pd.Series) -> dict:
    s = pd.to_numeric(series, errors="coerce").dropna()
    if s.empty:
        return {"n": 0}
    return {
        "n": int(s.shape[0]),
        "mean": float(s.mean()),
        "std": float(s.std(ddof=1)) if s.shape[0] > 1 else 0.0,
        "p50": float(s.quantile(0.50)),
        "p90": float(s.quantile(0.90)),
        "p95": float(s.quantile(0.95)),
        "min": float(s.min()),
        "max": float(s.max()),
    }


def eleven_cost(chars_month: np.ndarray, plan_cfg: dict) -> tuple[np.ndarray, float]:
    fee = float(plan_cfg["fee"])
    inc = float(plan_cfg["included"])
    over = plan_cfg.get("overage_1k", None)
    exceed = chars_month - inc
    prob_exceed = float(np.mean(exceed > 0))

    if over is None:
        # si no hay overage y te pasas, este plan no es válido
        cost = np.where(exceed > 0, np.nan, fee)
        return cost.astype(float), prob_exceed

    over = float(over)
    extra = np.maximum(0.0, exceed)
    cost = fee + (extra / 1000.0) * over
    return cost.astype(float), prob_exceed


def llm_cost(prompt_tokens_month: np.ndarray, completion_tokens_month: np.ndarray, pricing: dict) -> np.ndarray:
    p_in = float(pricing["in"])
    p_out = float(pricing["out"])
    return (prompt_tokens_month / 1000.0) * p_in + (completion_tokens_month / 1000.0) * p_out


def main():
    args = parse_args()
    csv_path = Path(args.csv)

    df = pd.read_csv(csv_path)
    df.columns = df.columns.str.strip()

    # Tipos numéricos (tolerantes a vacíos)
    num_cols = ["call_duration_s", "stt_seconds", "tts_chars", "llm_calls", "llm_prompt_tokens", "llm_completion_tokens"]
    for c in num_cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")

    # Filtrado por experimento si existe
    if args.experiment:
        if "experiment" not in df.columns:
            raise SystemExit("No existe columna 'experiment' en el CSV.")
        df = df[df["experiment"].astype(str) == args.experiment].copy()

    if df.empty:
        raise SystemExit("No hay filas tras el filtro. Revisa --experiment o el CSV.")

    # Cargar planes
    if args.plans_json:
        plans = json.loads(args.plans_json)
    else:
        plans = dict(ELEVEN_PLANS)

    if args.add_payg:
        plans["PAYG"] = dict(DEFAULT_PAYG_TTS)

    volumes = [int(x.strip()) for x in args.volumes.split(",") if x.strip()]

    # ----- Descriptivos por llamada -----
    print("\n=== DESCRIPTIVOS POR LLAMADA ===")
    for c in ["call_duration_s", "stt_seconds", "tts_chars", "llm_calls", "llm_prompt_tokens", "llm_completion_tokens"]:
        if c in df.columns:
            print(f"{c}: {describe(df[c])}")

    # Arrays base (por llamada)
    stt_sec = df["stt_seconds"].fillna(0).to_numpy(dtype=float)
    tts_chars = df["tts_chars"].fillna(0).to_numpy(dtype=float)
    pt = df["llm_prompt_tokens"].fillna(0).to_numpy(dtype=float)
    ct = df["llm_completion_tokens"].fillna(0).to_numpy(dtype=float)
    

    rng = np.random.default_rng(args.seed)

    rows_out = []

    print("\n=== FORECAST MENSUAL (bootstrap) ===")
    for N in volumes:
        idx = rng.integers(0, len(df), size=(args.sims, N))

        stt_month_sec = stt_sec[idx].sum(axis=1)
        tts_month_chars = tts_chars[idx].sum(axis=1)

        tts_chars_mean = float(tts_month_chars.mean())
        tts_chars_p95  = float(np.percentile(tts_month_chars, 95))

        pt_month = pt[idx].sum(axis=1)
        ct_month = ct[idx].sum(axis=1)

        # STT mensual
        stt_month_cost = (stt_month_sec / 60.0) * float(args.dg_per_min)

        # LLM mensual (what-if con los mismos tokens)
        llm_month_costs = {}
        for name, pr in DEFAULT_LLM_PRICING.items():
            llm_month_costs[name] = llm_cost(pt_month, ct_month, pr)

        # TTS mensual por plan
        plan_stats = []
        for plan_name, cfg in plans.items():
            tts_cost_arr, prob_exceed = eleven_cost(tts_month_chars, cfg)
            valid = np.isfinite(tts_cost_arr)
            if not np.any(valid):
                mean_cost = float("nan")
                p95_cost = float("nan")
            else:
                mean_cost = float(np.mean(tts_cost_arr[valid]))
                p95_cost = float(np.percentile(tts_cost_arr[valid], 95))
            plan_stats.append({
                "plan": plan_name,
                "tts_mean": mean_cost,
                "tts_p95": p95_cost,
                "prob_exceed": prob_exceed,
                "fee": float(cfg["fee"]),
                "included": float(cfg["included"]),
                "overage_1k": cfg.get("overage_1k", None),
                "price_per_1k": cfg.get("price_per_1k", None),
                "valid": bool(np.any(valid)),
            })

        plan_df = pd.DataFrame(plan_stats)
        plan_df = plan_df.sort_values(["valid", "tts_mean"], ascending=[False, True], na_position="last").reset_index(drop=True)
        best_plan = plan_df.iloc[0].to_dict() if len(plan_df) else None

        # --- Coste mensual TTS del mejor plan (por simulación) ---
        best_cfg = plans[best_plan["plan"]] if best_plan else None
        if best_cfg is not None:
            tts_best_arr, _ = eleven_cost(tts_month_chars, best_cfg)  # (sims,)
        else:
            tts_best_arr = np.full_like(stt_month_cost, np.nan, dtype=float)


        # Resumen consola
        print(f"\n--- {N} llamadas/mes ---")
        print(f"STT: mean=${stt_month_cost.mean():.2f} | p95=${np.percentile(stt_month_cost, 95):.2f} | min/mes mean={(stt_month_sec.mean()/60.0):.1f}")
        print(f"TTS chars/mes: mean={tts_chars_mean:,.0f} | p95={tts_chars_p95:,.0f}")
        for name, arr in llm_month_costs.items():
            print(f"LLM {name}: mean=${arr.mean():.2f} | p95=${np.percentile(arr, 95):.2f}")

        # --- Costes por llamada / por minuto (usando minutos STT como denominador) ---
        stt_min_month = stt_month_sec / 60.0  # (sims,)

        # STT
        stt_per_call = stt_month_cost / N
        stt_per_min  = np.divide(stt_month_cost, stt_min_month, out=np.full_like(stt_month_cost, np.nan), where=stt_min_month > 0)

        # TTS (mejor plan)
        tts_per_call = tts_best_arr / N
        tts_per_min  = np.divide(tts_best_arr, stt_min_month, out=np.full_like(tts_best_arr, np.nan), where=stt_min_month > 0)

        print(f"STT $/llamada: mean=${np.nanmean(stt_per_call):.4f} | p95=${np.nanpercentile(stt_per_call,95):.4f}")
        print(f"STT $/min:     mean=${np.nanmean(stt_per_min):.4f} | p95=${np.nanpercentile(stt_per_min,95):.4f}")
        print(f"TTS $/llamada (best): mean=${np.nanmean(tts_per_call):.4f} | p95=${np.nanpercentile(tts_per_call,95):.4f}")
        print(f"TTS $/min (best):     mean=${np.nanmean(tts_per_min):.4f} | p95=${np.nanpercentile(tts_per_min,95):.4f}")

        # LLM + TOTAL (por modelo)
        for model_name, llm_arr in llm_month_costs.items():
            total_arr = stt_month_cost + tts_best_arr + llm_arr

            llm_per_call = llm_arr / N
            total_per_call = total_arr / N

            llm_per_min = np.divide(llm_arr, stt_min_month, out=np.full_like(llm_arr, np.nan), where=stt_min_month > 0)
            total_per_min = np.divide(total_arr, stt_min_month, out=np.full_like(total_arr, np.nan), where=stt_min_month > 0)

            print(f"LLM {model_name} $/llamada: mean=${np.nanmean(llm_per_call):.4f} | p95=${np.nanpercentile(llm_per_call,95):.4f}")
            print(f"LLM {model_name} $/min:     mean=${np.nanmean(llm_per_min):.4f} | p95=${np.nanpercentile(llm_per_min,95):.4f}")
            print(f"TOTAL ({model_name}) $/llamada: mean=${np.nanmean(total_per_call):.4f} | p95=${np.nanpercentile(total_per_call,95):.4f}")
            print(f"TOTAL ({model_name}) $/min:     mean=${np.nanmean(total_per_min):.4f} | p95=${np.nanpercentile(total_per_min,95):.4f}")

        if best_plan:
            print(
                f"TTS mejor plan (coste esperado): {best_plan['plan']} | "
                f"mean=${best_plan['tts_mean']:.2f} | p95=${best_plan['tts_p95']:.2f} | "
                f"P(exceso)={best_plan['prob_exceed']:.1%} | fee=${best_plan['fee']:.0f} | incluidos={int(best_plan['included'])}"
            )

        # Guardar filas para export
        for name, arr in llm_month_costs.items():
            # Total mensual = STT + TTS(plan) + LLM(model)
            cfg = plans[best_plan["plan"]] if best_plan else None
            if cfg is None:
                continue
            tts_best_arr, _ = eleven_cost(tts_month_chars, cfg)
            total_arr = stt_month_cost + tts_best_arr + arr

            rows_out.append({
                "experiment_filter": args.experiment or "",
                "calls_per_month": N,
                "best_plan": best_plan["plan"] if best_plan else "",
                "stt_mean": float(stt_month_cost.mean()),
                "stt_p95": float(np.percentile(stt_month_cost, 95)),
                "tts_mean_best": float(np.nanmean(tts_best_arr)),
                "tts_p95_best": float(np.nanpercentile(tts_best_arr, 95)),
                "tts_prob_exceed_best": float(best_plan["prob_exceed"]) if best_plan else np.nan,
                "llm_model": name,
                "llm_mean": float(arr.mean()),
                "llm_p95": float(np.percentile(arr, 95)),
                "total_mean": float(np.nanmean(total_arr)),
                "total_p95": float(np.nanpercentile(total_arr, 95)),
                "avg_cost_per_call_mean": float(np.nanmean(total_arr) / N),
                "avg_cost_per_call_p95": float(np.nanpercentile(total_arr, 95) / N),
                "chars_month_mean": float(tts_month_chars.mean()),
                "chars_month_p95": float(np.percentile(tts_month_chars, 95)),
                "stt_minutes_month_mean": float((stt_month_sec.mean()) / 60.0),
                "prompt_tokens_month_mean": float(pt_month.mean()),
                "completion_tokens_month_mean": float(ct_month.mean()),
            })

        # Mostrar ranking TTS
        print("\nTop planes TTS (por coste esperado):")
        print(plan_df.to_string(index=False))

    # Export opcional
    if args.out:
        out_path = Path(args.out)
        out_df = pd.DataFrame(rows_out)
        out_df.to_csv(out_path, index=False)
        print(f"\n✅ Guardado resumen en: {out_path}")


if __name__ == "__main__":
    main()