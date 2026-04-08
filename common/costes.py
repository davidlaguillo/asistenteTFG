# core/costes.py
import os
import json
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Optional, Tuple

# Si ya tienes algo parecido en core.tools, usa eso:
from core.tools import get_backend_llamadas

def D(x) -> Decimal:
    return Decimal(str(x))

def money(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)  # 6 decimales

@dataclass

class Pricing:
    deepgram_per_min: Decimal = field(default_factory=lambda: D(os.getenv("PRICE_DG_PER_MIN", "0")))
    eleven_per_1k_chars: Decimal = field(default_factory=lambda: D(os.getenv("PRICE_ELEVEN_PER_1K_CHARS", "0")))

    llm_json: Dict = field(default_factory=lambda: json.loads(os.getenv("PRICE_LLM_JSON", "{}") or "{}"))

    llm_default_prompt_per_1k: Decimal = field(default_factory=lambda: D(os.getenv("PRICE_LLM_DEFAULT_PROMPT_PER_1K", "0")))
    llm_default_completion_per_1k: Decimal = field(default_factory=lambda: D(os.getenv("PRICE_LLM_DEFAULT_COMPLETION_PER_1K", "0")))

    def llm_rates(self, model: str) -> Tuple[Decimal, Decimal]:
        m = (model or "").strip()
        obj = self.llm_json.get(m)
        if isinstance(obj, dict):
            return (D(obj.get("prompt_per_1k", "0")), D(obj.get("completion_per_1k", "0")))
        return (self.llm_default_prompt_per_1k, self.llm_default_completion_per_1k)

@dataclass
class CostTracker:
    sample_rate: int
    pricing: Pricing = field(default_factory=Pricing)

    # STT
    stt_audio_bytes: int = 0

    # TTS
    tts_chars: int = 0

    # LLM (acumulado)
    llm_calls: int = 0
    llm_prompt_tokens: int = 0
    llm_completion_tokens: int = 0

    # opcional: desglose por modelo
    llm_by_model: Dict[str, Dict[str, int]] = field(default_factory=dict)

    def add_stt_bytes(self, n: int):
        if n > 0:
            self.stt_audio_bytes += int(n)

    def add_tts_chars(self, n: int):
        if n > 0:
            self.tts_chars += int(n)

    def add_llm_usage(self, model: str, prompt_tokens: int, completion_tokens: int):
        self.llm_calls += 1
        p = int(prompt_tokens or 0)
        c = int(completion_tokens or 0)
        self.llm_prompt_tokens += p
        self.llm_completion_tokens += c

        key = (model or "unknown")
        d = self.llm_by_model.setdefault(key, {"calls": 0, "prompt": 0, "completion": 0})
        d["calls"] += 1
        d["prompt"] += p
        d["completion"] += c

    def stt_seconds(self) -> Decimal:
        if self.sample_rate <= 0:
            return D(0)
        # 16-bit mono => 2 bytes por muestra
        return D(self.stt_audio_bytes) / D(2 * self.sample_rate)

    def stt_cost(self) -> Decimal:
        mins = self.stt_seconds() / D(60)
        return money(mins * self.pricing.deepgram_per_min)

    def tts_cost(self) -> Decimal:
        return money((D(self.tts_chars) / D(1000)) * self.pricing.eleven_per_1k_chars)

    def llm_cost(self) -> Decimal:
        total = D(0)
        for model, u in self.llm_by_model.items():
            pr_in, pr_out = self.pricing.llm_rates(model)
            total += (D(u["prompt"]) / D(1000)) * pr_in
            total += (D(u["completion"]) / D(1000)) * pr_out
        # si nunca registraste por modelo (por lo que sea), usa acumulado con default
        if not self.llm_by_model and (self.llm_prompt_tokens or self.llm_completion_tokens):
            pr_in, pr_out = (self.pricing.llm_default_prompt_per_1k, self.pricing.llm_default_completion_per_1k)
            total += (D(self.llm_prompt_tokens) / D(1000)) * pr_in
            total += (D(self.llm_completion_tokens) / D(1000)) * pr_out
        return money(total)

    def total_cost(self) -> Decimal:
        return money(self.stt_cost() + self.tts_cost() + self.llm_cost())


# ---------- Helpers “globales” (usan el backend por llamada) ----------

def record_tts_chars(text: str):
    sess = get_backend_llamadas()
    if not sess:
        return
    try:
        sess.costs.add_tts_chars(len(text or ""))
    except Exception:
        pass

def record_llm_usage(model: str, prompt_tokens: int, completion_tokens: int):
    sess = get_backend_llamadas()
    if not sess:
        return
    try:
        sess.costs.add_llm_usage(model, prompt_tokens, completion_tokens)
    except Exception:
        pass