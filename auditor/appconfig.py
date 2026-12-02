from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import yaml
from dotenv import load_dotenv

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config.yaml"
ENV_PATH = Path(__file__).resolve().parents[1] / ".env"

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"

_dotenv_loaded = False


def _ensure_dotenv_loaded() -> None:
    global _dotenv_loaded
    if not _dotenv_loaded:
        load_dotenv(ENV_PATH)
        _dotenv_loaded = True


def get_api_key() -> str:
    """The API key for any backend that needs one. Read from the environment (.env via
    python-dotenv, or a real environment variable) - never from config.yaml, which is
    committed to the repository (secção D.11 do briefing)."""
    _ensure_dotenv_loaded()
    return os.environ.get("AUDITOR_API_KEY", "")


def _local_config_path(path: Path | str) -> Path:
    """config.yaml -> config.local.yaml, no mesmo directório. O ficheiro do repositório fica
    só com os valores por defeito; as definições reais do utilizador (backend, modelos,
    base_url, limites) vivem aqui, fora do Git, e sobrevivem a trocar de zip/fazer pull
    (secção 7 do pedido de correcção)."""
    p = Path(path)
    return p.with_name(f"{p.stem}.local{p.suffix}")


def _deep_merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(path: Path | str = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    local_path = _local_config_path(path)
    if local_path.exists():
        try:
            with open(local_path, encoding="utf-8") as f:
                local_config = yaml.safe_load(f) or {}
        except yaml.YAMLError as exc:
            # config.local.yaml corrompido (ex.: processo morto a meio de uma gravação
            # anterior) nunca deve impedir a aplicação de arrancar - é exactamente o tipo de
            # falha ("não arranca/crasha completamente") que motivou este pedido de correcção.
            # Ignora-se o ficheiro local e segue-se só com os valores por defeito do config.yaml.
            print(f"[appconfig] aviso: '{local_path}' está corrompido ({exc}) - a ignorar e a usar só os valores por defeito.")
            local_config = {}
        config = _deep_merge(config, local_config)
    return config


def save_config(config: dict, path: Path | str = CONFIG_PATH) -> None:
    """Grava sempre em config.local.yaml (nunca no config.yaml do repositório), para que as
    definições do utilizador não se percam ao trocar o zip do projecto ou fazer git pull.
    Escreve num ficheiro temporário e só depois substitui o destino (rename atómico), para que
    um crash a meio da escrita nunca deixe config.local.yaml corrompido e impeça a aplicação de
    voltar a arrancar."""
    local_path = _local_config_path(path)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = local_path.with_name(f"{local_path.name}.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(config, f, allow_unicode=True, sort_keys=False)
    tmp_path.replace(local_path)


def _build_client_for_backend(config: dict, backend: str):
    from auditor.llm import OllamaClient, OpenAICompatClient

    if backend == "ollama":
        llm_cfg = config["llm"]
        return OllamaClient(
            base_url=llm_cfg["ollama_url"],
            num_ctx=llm_cfg.get("num_ctx", 4096),
            keep_alive=llm_cfg.get("ollama_keep_alive", "30m"),
        )
    if backend == "openai_compatible":
        oc = config["llm"].get("openai_compatible", {})
        return OpenAICompatClient(
            base_url=oc.get("base_url", GEMINI_BASE_URL),
            api_key=get_api_key(),
            requests_per_minute=config["llm"].get("requests_per_minute", 8),
            daily_limit=config["llm"].get("daily_limit", 450),
        )
    raise ValueError(f"backend de LLM desconhecido em config.yaml: {backend}")


def build_llm_client(config: dict):
    """The single global-backend client (`llm.backend`). Kept for callers - like the
    Definições "Testar ligação" endpoints - that only care about one backend at a time."""
    return _build_client_for_backend(config, config["llm"]["backend"])


def build_llm_client_for_task(config: dict, task: str):
    """Each pipeline task (analise, keywords, perfil, anuncios) can use its own backend and
    model - not just one global backend (secção D.12 do briefing). Falls back to the global
    `llm.backend` when a task has none configured, so Ollama keeps working as the default."""
    task_cfg = config["llm"].get("tasks", {}).get(task, {})
    backend = task_cfg.get("backend") or config["llm"]["backend"]
    return _build_client_for_backend(config, backend)


def model_for_task(config: dict, task: str) -> str:
    return config["llm"].get("tasks", {}).get(task, {}).get("model", "") or ""


# Tarefas com poucas chamadas por auditoria (secção "qualidade com modelos gratuitos"):
# perfil extrai o perfil + as ofertas verificadas (2 chamadas), e keywords só pede a síntese
# inferida (1 chamada, desde que as sementes passaram a ser derivadas em Python). Vale a pena
# gastar aqui um modelo "flash" normal em vez do "flash-lite", porque o volume é baixo.
QUALITY_FIRST_TASKS = ("perfil", "keywords")
# analise corre uma vez por página analisada (até ao limite configurado) e anuncios faz
# várias chamadas por template (lotes + rondas de correcção) - aqui o "flash-lite" mantém a
# quota gratuita a durar sem gastar tudo numa só auditoria.
HIGH_VOLUME_TASKS = ("analise", "anuncios")


def _best_model_match(models: list[str], *, require: str, exclude: str = "") -> Optional[str]:
    candidates = [m for m in models if require in m.lower() and (not exclude or exclude not in m.lower())]
    if not candidates:
        return None
    # Prefere um alias "-latest" (nunca fica desactualizado) a uma versão com data fixa.
    latest = [m for m in candidates if "latest" in m.lower()]
    return (latest or candidates)[0]


def suggest_models_per_task(models: list[str]) -> dict[str, Optional[str]]:
    """A partir dos modelos que a própria API devolve (nunca um palpite nosso, nem um nome
    fixo no código - a lista de modelos muda com demasiada frequência para isso), sugere um
    modelo melhor para as tarefas de baixo volume e um mais barato/rápido para as de alto
    volume, para tirar o máximo partido de um plano gratuito sem o esgotar numa só auditoria."""
    lite = _best_model_match(models, require="flash-lite")
    flash = _best_model_match(models, require="flash", exclude="lite")
    quality_model = flash or lite
    volume_model = lite or flash
    return {task: quality_model for task in QUALITY_FIRST_TASKS} | {task: volume_model for task in HIGH_VOLUME_TASKS}
