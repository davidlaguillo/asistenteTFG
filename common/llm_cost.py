# core/llm_cost_callback.py
from typing import Any, Dict, Optional, Tuple
from langchain_core.callbacks import BaseCallbackHandler
from common.costes import record_llm_usage

def _extract_usage_and_model(llm_result: Any, kwargs: Dict) -> Tuple[str, int, int]:
    model = "unknown"
    prompt = 0
    completion = 0

    # 1) Ruta típica OpenAI/Azure en LangChain: llm_result.llm_output.token_usage
    llm_output = getattr(llm_result, "llm_output", None) or {}
    if isinstance(llm_output, dict):
        tu = llm_output.get("token_usage") or {}
        if isinstance(tu, dict):
            prompt = int(tu.get("prompt_tokens") or 0)
            completion = int(tu.get("completion_tokens") or 0)

        model = (llm_output.get("model_name")
                 or llm_output.get("model")
                 or model)

    # 2) Fallback: mirar response_metadata del mensaje
    try:
        gens = getattr(llm_result, "generations", None)
        if gens and gens[0] and gens[0][0]:
            msg = gens[0][0].message
            meta = getattr(msg, "response_metadata", {}) or {}
            tu2 = meta.get("token_usage") or {}
            if isinstance(tu2, dict):
                prompt = prompt or int(tu2.get("prompt_tokens") or 0)
                completion = completion or int(tu2.get("completion_tokens") or 0)
            model = model if model != "unknown" else (meta.get("model_name") or meta.get("model") or model)
    except Exception:
        pass

    # 3) Fallback: params de invocación
    inv = (kwargs or {}).get("invocation_params") or {}
    model = model if model != "unknown" else (inv.get("model") or inv.get("model_name") or model)

    return (model, prompt, completion)

class LLMUsageCostCallback(BaseCallbackHandler):
    def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        model, prompt, completion = _extract_usage_and_model(response, kwargs)
        if prompt or completion:
            record_llm_usage(model, prompt, completion)

    def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        # Si quisieras contar “intentos” fallidos, aquí.
        return