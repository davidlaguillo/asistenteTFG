#!/usr/bin/env python3
import argparse
import json
import math

DEFAULT_DG_PER_MIN = 0.0092

LLM_PRICING = {
    "gpt-4.1-mini": {"in": 0.0004, "out": 0.0016},
    "DeepSeek-V3-0324": {"in": 0.00156, "out": 0.00624},
}

# ElevenLabs Flash/Turbo según tu tabla (Free/Starter sin overage)
ELEVEN_PLANS = {
    "Free":     {"fee": 0,    "included": 20_000,     "overage_1k": None},
    "Starter":  {"fee": 5,    "included": 60_000,     "overage_1k": None},
    "Creator":  {"fee": 22,   "included": 200_000,    "overage_1k": 0.15},
    "Pro":      {"fee": 99,   "included": 1_000_000,  "overage_1k": 0.12},
    "Scale":    {"fee": 330,  "included": 4_000_000,  "overage_1k": 0.09},
    "Business": {"fee": 1320, "included": 22_000_000, "overage_1k": 0.06},
}

def tts_monthly_cost(chars_month: float, plan: dict):
    fee = float(plan["fee"])
    inc = float(plan["included"])
    over = plan.get("overage_1k", None)

    if chars_month <= inc:
        return fee, 0.0, True  # total, extra_chars, valid

    extra = chars_month - inc
    if over is None:
        return float("nan"), extra, False

    total = fee + (extra / 1000.0) * float(over)
    return total, extra, True

def llm_monthly_cost(prompt_tokens_month: float, completion_tokens_month: float, pricing: dict):
    return (prompt_tokens_month/1000.0)*float(pricing["in"]) + (completion_tokens_month/1000.0)*float(pricing["out"])

def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--calls", type=int, required=True, help="Llamadas al mes")
    ap.add_argument("--stt-sec-mean", type=float, required=True, help="Segundos STT por llamada (media)")
    ap.add_argument("--tts-chars-mean", type=float, required=True, help="Caracteres TTS por llamada (media)")
    ap.add_argument("--prompt-tok-mean", type=float, required=True, help="Prompt tokens por llamada (media)")
    ap.add_argument("--completion-tok-mean", type=float, required=True, help="Completion tokens por llamada (media)")

    ap.add_argument("--dg-per-min", type=float, default=DEFAULT_DG_PER_MIN, help="Deepgram $/min")
    ap.add_argument("--plans-json", type=str, default="", help="Sobrescribe planes ElevenLabs con JSON")
    return ap.parse_args()

def main():
    args = parse_args()

    calls = int(args.calls)

    # consumos mensuales (deterministas)
    stt_sec_month = calls * float(args.stt_sec_mean)
    stt_min_month = stt_sec_month / 60.0

    tts_chars_month = calls * float(args.tts_chars_mean)

    prompt_month = calls * float(args.prompt_tok_mean)
    completion_month = calls * float(args.completion_tok_mean)

    stt_cost_month = stt_min_month * float(args.dg_per_min)

    # planes
    plans = dict(ELEVEN_PLANS)
    if args.plans_json:
        plans = json.loads(args.plans_json)

    # TTS por plan
    tts_rows = []
    for name, cfg in plans.items():
        cost, extra, valid = tts_monthly_cost(tts_chars_month, cfg)
        tts_rows.append((name, cost, extra, valid, cfg["fee"], cfg["included"], cfg.get("overage_1k", None)))

    # elegir el más barato (válido)
    tts_valid = [r for r in tts_rows if r[3] and not math.isnan(r[1])]
    best = min(tts_valid, key=lambda r: r[1]) if tts_valid else None

    # LLM what-if
    llm_costs = {}
    for model, pr in LLM_PRICING.items():
        llm_costs[model] = llm_monthly_cost(prompt_month, completion_month, pr)

    # prints
    print(f"\n=== CÁLCULO DETERMINISTA (sin bootstrap) ===")
    print(f"Llamadas/mes: {calls:,}")
    print(f"STT min/mes: {stt_min_month:,.1f} | coste STT/mes: ${stt_cost_month:,.2f}")
    print(f"TTS chars/mes: {tts_chars_month:,.0f}")

    print("\nLLM (what-if con mismos tokens):")
    for model, c in llm_costs.items():
        print(f"  {model}: ${c:,.2f} / mes  (prompt={prompt_month:,.0f} tok, out={completion_month:,.0f} tok)")

    if best:
        print(f"\nTTS mejor plan: {best[0]} | coste/mes: ${best[1]:,.2f} | fee=${best[4]} | incluidos={best[5]:,} | extra_chars={best[2]:,.0f}")
    else:
        print("\nTTS: no hay plan válido para este consumo (revisa planes / overage).")

    print("\nDetalle TTS por plan:")
    for name, cost, extra, valid, fee, inc, over in sorted(tts_rows, key=lambda r: (not r[3], r[1] if not math.isnan(r[1]) else 1e18)):
        cost_str = "N/A" if (not valid or math.isnan(cost)) else f"${cost:,.2f}"
        over_str = "×" if over is None else f"{over}"
        print(f"  {name:8s} cost={cost_str:>10} | fee=${fee:<5} | inc={int(inc):>9,} | overage_1k={over_str:<4} | extra={extra:,.0f}")

if __name__ == "__main__":
    main()