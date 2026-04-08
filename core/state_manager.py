# core/state_manager.py
# Carga el archivo states.yaml y devuelve prompts y configuraciones

import yaml
import os

# Base directory del proyecto
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_yaml_file(path: str):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _resolve_repo_path(path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(BASE_DIR, path)

def load_states():
    return _load_yaml_file(os.path.join(BASE_DIR, "data/states.yaml"))


def load_procedures():
    return _load_yaml_file(os.path.join(BASE_DIR, "data/procedures.yaml"))


def get_prompt_file_contents(path: str) -> str:
    resolved = _resolve_repo_path(path)
    with open(resolved, "r", encoding="utf-8") as f:
        return f.read()

def get_state_prompt(state_name: str) -> str:
    states = load_states()
    return get_prompt_file_contents(states[state_name]["prompt_file"])


def get_procedure_prompt(procedure_key: str) -> str:
    procedures = load_procedures()
    return get_prompt_file_contents(procedures[procedure_key]["prompt_file"])

def get_global_prompt():
    with open(os.path.join(BASE_DIR, "data/prompts/global_prompt.txt"), "r", encoding="utf-8") as f:
        return f.read()
    
def get_control_prompt():
    with open(os.path.join(BASE_DIR, "data/prompts/control.txt"), "r", encoding="utf-8") as f:
        return f.read()

def get_costar_prompt():
    with open(os.path.join(BASE_DIR, "data/prompts/co-star.txt"), "r", encoding="utf-8") as f:
        return f.read()
