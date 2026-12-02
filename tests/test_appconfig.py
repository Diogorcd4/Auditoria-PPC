"""Testes para a camada de definições persistentes (secção 7): config.yaml no repositório
fica só com valores por defeito, e as definições reais do utilizador vivem em
config.local.yaml (fora do Git), fundidas por cima no arranque."""

from pathlib import Path

import yaml

from auditor.appconfig import load_config, save_config, suggest_models_per_task


def _write_yaml(path: Path, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def test_load_config_returns_the_base_file_when_there_is_no_local_override(tmp_path):
    base = tmp_path / "config.yaml"
    _write_yaml(base, {"app_name": "Auditor", "llm": {"backend": "ollama"}})

    config = load_config(base)
    assert config["app_name"] == "Auditor"
    assert config["llm"]["backend"] == "ollama"


def test_load_config_merges_config_local_yaml_on_top_of_the_base_file(tmp_path):
    base = tmp_path / "config.yaml"
    _write_yaml(base, {"app_name": "Auditor", "llm": {"backend": "ollama", "num_ctx": 4096}, "crawl": {"max_pages": 25}})
    local = tmp_path / "config.local.yaml"
    _write_yaml(local, {"llm": {"backend": "openai_compatible"}})

    config = load_config(base)
    # o backend foi substituído pela definição local...
    assert config["llm"]["backend"] == "openai_compatible"
    # ...mas as restantes chaves de "llm" (não tocadas no ficheiro local) sobrevivem, e
    # "crawl" (ausente do ficheiro local) também sobrevive - é um merge, não uma substituição.
    assert config["llm"]["num_ctx"] == 4096
    assert config["crawl"]["max_pages"] == 25


def test_save_config_never_touches_the_repository_config_yaml(tmp_path):
    base = tmp_path / "config.yaml"
    _write_yaml(base, {"app_name": "Auditor"})
    original_bytes = base.read_bytes()

    save_config({"app_name": "Nome Novo"}, base)

    assert base.read_bytes() == original_bytes  # config.yaml do repositório nunca é escrito
    assert (tmp_path / "config.local.yaml").exists()
    assert load_config(base)["app_name"] == "Nome Novo"


def test_settings_survive_a_fresh_copy_of_config_yaml_as_long_as_config_local_yaml_stays(tmp_path):
    """Simula trocar o zip do projecto: config.yaml é substituído por uma cópia nova (por
    defeito), mas config.local.yaml (nunca enviado com o zip) fica no mesmo sítio."""
    base = tmp_path / "config.yaml"
    _write_yaml(base, {"llm": {"backend": "openai_compatible", "tasks": {"analise": {"model": "gemini-flash-lite-latest"}}}})
    save_config({"llm": {"backend": "openai_compatible", "tasks": {"analise": {"model": "modelo-do-utilizador"}}}}, base)

    # "novo zip": o config.yaml de defeito é reescrito, mas o local.yaml mantém-se.
    _write_yaml(base, {"llm": {"backend": "openai_compatible", "tasks": {"analise": {"model": "gemini-flash-lite-latest"}}}})

    config = load_config(base)
    assert config["llm"]["tasks"]["analise"]["model"] == "modelo-do-utilizador"


def test_config_round_trips_accented_pt_pt_text_without_mojibake(tmp_path):
    base = tmp_path / "config.yaml"
    _write_yaml(base, {"app_name": "Auditor"})
    save_config({"app_name": "Já não é preciso conversão nenhuma"}, base)

    assert load_config(base)["app_name"] == "Já não é preciso conversão nenhuma"


def test_load_config_recovers_from_a_corrupted_config_local_yaml(tmp_path):
    """Um config.local.yaml corrompido (ex.: processo morto a meio de uma gravação anterior)
    nunca deve impedir a aplicação de arrancar - é exactamente o tipo de falha ("não
    arranca/crasha completamente") que motivou o pedido de correcção original. Deve ignorar-se
    o ficheiro local corrompido e seguir só com os valores por defeito do config.yaml."""
    base = tmp_path / "config.yaml"
    _write_yaml(base, {"app_name": "Auditor", "llm": {"backend": "ollama"}})
    (tmp_path / "config.local.yaml").write_text("isto: não: é: yaml: válido: [", encoding="utf-8")

    config = load_config(base)
    assert config["app_name"] == "Auditor"
    assert config["llm"]["backend"] == "ollama"


def test_save_config_writes_atomically_leaving_no_tmp_file_behind(tmp_path):
    base = tmp_path / "config.yaml"
    _write_yaml(base, {"app_name": "Auditor"})

    save_config({"app_name": "Nome Novo"}, base)

    assert (tmp_path / "config.local.yaml").exists()
    assert list(tmp_path.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# Sugestão de modelo por tarefa (qualidade com modelos gratuitos): perfil/termos usam o
# "flash" normal (poucas chamadas, vale a pena a qualidade); análise/anúncios usam o
# "flash-lite" (muitas chamadas, mantém a quota gratuita a durar). Nunca inventa um nome de
# modelo - só escolhe entre os que a própria API devolveu.
# ---------------------------------------------------------------------------


def test_suggest_models_per_task_splits_quality_vs_volume_tasks():
    models = ["gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-2.5-pro"]
    suggestions = suggest_models_per_task(models)
    assert suggestions["perfil"] == "gemini-2.5-flash"
    assert suggestions["keywords"] == "gemini-2.5-flash"
    assert suggestions["analise"] == "gemini-2.5-flash-lite"
    assert suggestions["anuncios"] == "gemini-2.5-flash-lite"


def test_suggest_models_per_task_prefers_a_latest_alias_over_a_dated_version():
    models = ["gemini-1.5-flash-lite-001", "gemini-flash-lite-latest", "gemini-flash-latest", "gemini-1.5-flash-002"]
    suggestions = suggest_models_per_task(models)
    assert suggestions["anuncios"] == "gemini-flash-lite-latest"
    assert suggestions["perfil"] == "gemini-flash-latest"


def test_suggest_models_per_task_falls_back_to_flash_when_no_lite_variant_exists():
    models = ["gemini-2.5-flash", "gemini-2.5-pro"]
    suggestions = suggest_models_per_task(models)
    assert suggestions["anuncios"] == "gemini-2.5-flash"
    assert suggestions["perfil"] == "gemini-2.5-flash"


def test_suggest_models_per_task_falls_back_to_lite_when_no_plain_flash_variant_exists():
    models = ["gemini-2.5-flash-lite", "gemini-2.5-pro"]
    suggestions = suggest_models_per_task(models)
    assert suggestions["perfil"] == "gemini-2.5-flash-lite"
    assert suggestions["anuncios"] == "gemini-2.5-flash-lite"


def test_suggest_models_per_task_returns_none_when_no_flash_model_exists_at_all():
    suggestions = suggest_models_per_task(["gemini-2.5-pro"])
    assert all(v is None for v in suggestions.values())


def test_suggest_models_per_task_never_invents_a_model_not_in_the_list():
    models = ["gemini-2.5-flash-lite"]
    suggestions = suggest_models_per_task(models)
    assert set(v for v in suggestions.values() if v) <= set(models)
