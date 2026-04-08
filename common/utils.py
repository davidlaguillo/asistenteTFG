# core/utils.py
# Funciones auxiliares genéricas

import datetime, json, os
import time
from contextlib import contextmanager

def timestamp():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def save_json(obj, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)

def log(msg):
    print(f"[{timestamp()}] {msg}", flush=True)

def log_prompt(llm_name: str, messages: list):
    """
    Guarda los prompts enviados a los LLMs en un archivo de log.
    """
    os.makedirs("logs", exist_ok=True)
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    safe_messages = []
    for m in messages:
        # Asegura que sea serializable
        safe_messages.append({
            "role": m.get("role"),
            "content": m.get("content", "")
        })

    with open("logs/prompts.log", "a", encoding="utf-8") as f:
        f.write(f"\n[{timestamp}] --- {llm_name} ---\n")
        f.write(json.dumps(safe_messages, ensure_ascii=False, indent=2))
        f.write("\n" + "="*80 + "\n")

def guardar_chat(messages, filename="logs/chat.log"):
    os.makedirs("logs", exist_ok=True)

    with open(filename, "w", encoding="utf-8") as f:
        for m in messages:
            # m.type devuelve: "human", "ai", "system", "tool", etc.
            role = m.type  
            content = m.content

            if role == "human":
                label = "Humano"
            elif role == "ai":
                label = "IA"
            elif role == "system":
                label = "Sistema"
            else:
                label = role.capitalize()

            f.write(f"{label}: {content}\n\n")

@contextmanager
def timed_block(label: str):
    """
    Mide el tiempo de ejecución de un bloque de código y lo muestra con formato.
    Uso:
        with timed_block("STT"):
            ...
    """
    start = time.time()
    yield
    elapsed = time.time() - start
    #log(f"[⏱ {label}] Tardó {elapsed:.2f}s")