import json

import httpx
import pytest

from auditor.llm.mock import MockLLMClient
from auditor.pipeline import (
    PipelineConfig,
    STEPS,
    delete_saved_audit,
    domain_of,
    find_resumable_audit_id,
    load_history,
    load_saved_audit,
    run_audit_sync,
    run_pipeline,
)

FIXTURES = {
    "analise": "analysis_page.json",
    "sintese": "site_synthesis.json",
    "keywords": "keywords_synthesis.json",
    "perfil": "site_profile.json",
}


def _write_site(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(
        """<!doctype html><html><head><meta charset="utf-8"><title>Clínica Teste</title>
        <meta name="description" content="Uma clínica de teste"></head>
        <body>
        <nav><a href="/contacto/">Contacto</a></nav>
        <h1>Bem-vindo à Clínica Teste</h1>
        <p>Marque a sua consulta de avaliação gratuita.</p>
        <button class="btn">Marcar consulta</button>
        <footer>Rodapé</footer>
        </body></html>""",
        encoding="utf-8",
    )
    (root / "contacto").mkdir(exist_ok=True)
    (root / "contacto" / "index.html").write_text(
        "<html><head><title>Contacto</title></head><body><h1>Fale connosco</h1></body></html>",
        encoding="utf-8",
    )


def _keyword_mock_transport():
    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("q")
        return httpx.Response(200, json=[query, []])

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_run_pipeline_runs_every_step_and_produces_a_final_report(make_site_server, tmp_path, browser):
    _write_site(tmp_path / "site")
    base_url = make_site_server(tmp_path / "site")
    llm = MockLLMClient(fixtures=FIXTURES)

    config = PipelineConfig(
        url=base_url,
        max_pages=5,
        delay_seconds=0,
        keyword_delay_seconds=0,
        keyword_use_alphabet=False,
        output_dir=tmp_path / "output",
        cache_dir=tmp_path / ".cache",
    )

    events = []
    async with httpx.AsyncClient(transport=_keyword_mock_transport()) as http_client:
        async for event in run_pipeline(config, llm, browser=browser, http_client=http_client):
            events.append(event)

    steps_seen = [e.step for e in events if e.status == "done"]
    assert steps_seen == STEPS
    assert all(e.status != "error" for e in events)

    report_event = next(e for e in events if e.step == "relatorio" and e.status == "done")
    report = report_event.data
    assert report["meta"]["domain"]
    assert report["meta"]["demo"] is False
    assert report["meta"]["pages_analyzed"] == len(report["pages"])
    assert set(report["business_categories"].keys()) == {
        "problemas", "caracteristicas", "motivos_para_comprar", "objeccoes_e_receios", "desejos", "crencas_e_mentalidade", "oportunidades",
    }
    assert report["profile"]["business_model"]["value"] in ("leads", "ecommerce")
    assert report["opportunities"]  # a fresh site with no tracking at all triggers several rules


@pytest.mark.asyncio
async def test_run_pipeline_writes_checkpoints_and_the_final_audit_json(make_site_server, tmp_path, browser):
    _write_site(tmp_path / "site")
    base_url = make_site_server(tmp_path / "site")
    llm = MockLLMClient(fixtures=FIXTURES)
    output_dir = tmp_path / "output"

    config = PipelineConfig(
        url=base_url,
        max_pages=3,
        delay_seconds=0,
        keyword_delay_seconds=0,
        keyword_use_alphabet=False,
        output_dir=output_dir,
        cache_dir=tmp_path / ".cache",
    )

    async with httpx.AsyncClient(transport=_keyword_mock_transport()) as http_client:
        async for _ in run_pipeline(config, llm, browser=browser, http_client=http_client):
            pass

    domain_dirs = [p for p in output_dir.iterdir() if p.is_dir()]
    assert len(domain_dirs) == 1
    run_dirs = list(domain_dirs[0].iterdir())
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]

    checkpoint_files = {p.stem for p in (run_dir / "checkpoints").glob("*.json")}
    assert checkpoint_files == set(STEPS)
    assert (run_dir / "audit.json").exists()

    index = json.loads((output_dir / "index.json").read_text(encoding="utf-8"))
    assert len(index) == 1
    assert index[0]["domain"]


@pytest.mark.asyncio
async def test_run_pipeline_resume_skips_steps_with_an_existing_checkpoint(make_site_server, tmp_path, browser):
    _write_site(tmp_path / "site")
    base_url = make_site_server(tmp_path / "site")
    llm = MockLLMClient(fixtures=FIXTURES)
    output_dir = tmp_path / "output"
    cache_dir = tmp_path / ".cache"

    audit_id = "fixed-run-id"
    config = PipelineConfig(
        url=base_url,
        max_pages=3,
        delay_seconds=0,
        keyword_delay_seconds=0,
        keyword_use_alphabet=False,
        output_dir=output_dir,
        cache_dir=cache_dir,
        only=["crawl", "tracking"],
        audit_id=audit_id,
    )
    async with httpx.AsyncClient(transport=_keyword_mock_transport()) as http_client:
        async for _ in run_pipeline(config, llm, browser=browser, http_client=http_client):
            pass

    resumed_config = PipelineConfig(
        url=base_url,
        max_pages=3,
        delay_seconds=0,
        keyword_delay_seconds=0,
        keyword_use_alphabet=False,
        output_dir=output_dir,
        cache_dir=cache_dir,
        only=["crawl", "tracking"],
        audit_id=audit_id,
        resume=True,
    )
    events = []
    async with httpx.AsyncClient(transport=_keyword_mock_transport()) as http_client:
        async for event in run_pipeline(resumed_config, llm, browser=browser, http_client=http_client):
            events.append(event)

    # a resumed step never emits "running" - it is loaded straight from its checkpoint
    assert not any(e.status == "running" for e in events)
    assert [e.step for e in events] == ["crawl", "tracking"]


@pytest.mark.asyncio
async def test_run_pipeline_resume_recovers_from_a_corrupted_checkpoint_file(make_site_server, tmp_path, browser):
    """Um checkpoint corrompido (ex.: processo interrompido a meio da escrita) nunca deve
    rebentar o --resume inteiro - o passo em causa deve simplesmente ser recalculado, como se
    nunca tivesse ficado concluído."""
    _write_site(tmp_path / "site")
    base_url = make_site_server(tmp_path / "site")
    llm = MockLLMClient(fixtures=FIXTURES)
    output_dir = tmp_path / "output"
    cache_dir = tmp_path / ".cache"

    audit_id = "fixed-run-id-corrupt"
    config = PipelineConfig(
        url=base_url,
        max_pages=3,
        delay_seconds=0,
        keyword_delay_seconds=0,
        keyword_use_alphabet=False,
        output_dir=output_dir,
        cache_dir=cache_dir,
        only=["crawl", "tracking"],
        audit_id=audit_id,
    )
    async with httpx.AsyncClient(transport=_keyword_mock_transport()) as http_client:
        async for _ in run_pipeline(config, llm, browser=browser, http_client=http_client):
            pass

    checkpoint_path = output_dir / domain_of(base_url) / audit_id / "checkpoints" / "crawl.json"
    checkpoint_path.write_text("isto não é JSON válido {", encoding="utf-8")

    resumed_config = PipelineConfig(
        url=base_url,
        max_pages=3,
        delay_seconds=0,
        keyword_delay_seconds=0,
        keyword_use_alphabet=False,
        output_dir=output_dir,
        cache_dir=cache_dir,
        only=["crawl", "tracking"],
        audit_id=audit_id,
        resume=True,
    )
    events = []
    async with httpx.AsyncClient(transport=_keyword_mock_transport()) as http_client:
        async for event in run_pipeline(resumed_config, llm, browser=browser, http_client=http_client):
            events.append(event)

    # o "crawl" (checkpoint corrompido) é recalculado - passa por "running"; o "tracking"
    # (checkpoint intacto) continua a ser só carregado.
    crawl_events = [e for e in events if e.step == "crawl"]
    assert any(e.status == "running" for e in crawl_events)
    assert any(e.status == "done" for e in crawl_events)
    tracking_events = [e for e in events if e.step == "tracking"]
    assert not any(e.status == "running" for e in tracking_events)


@pytest.mark.asyncio
async def test_run_pipeline_reports_a_failing_step_as_an_error_event_without_stopping(make_site_server, tmp_path, browser):
    _write_site(tmp_path / "site")
    base_url = make_site_server(tmp_path / "site")
    # No "perfil" fixture registered -> MockLLMClient falls back to default_response.json,
    # which doesn't exist, so generate_json will fail to validate it as a SiteProfile.
    llm = MockLLMClient(fixtures={"analise": "analysis_page.json", "sintese": "site_synthesis.json", "keywords": "keywords_synthesis.json"})

    config = PipelineConfig(
        url=base_url,
        max_pages=3,
        delay_seconds=0,
        keyword_delay_seconds=0,
        keyword_use_alphabet=False,
        output_dir=tmp_path / "output",
        cache_dir=tmp_path / ".cache",
    )

    events = []
    async with httpx.AsyncClient(transport=_keyword_mock_transport()) as http_client:
        async for event in run_pipeline(config, llm, browser=browser, http_client=http_client):
            events.append(event)

    perfil_events = [e for e in events if e.step == "perfil"]
    assert any(e.status == "error" for e in perfil_events)
    # the pipeline still reaches the end and reports on "anuncios"/"relatorio", even though
    # "perfil" failed - a broken step must never take down the rest of the audit
    assert any(e.step == "anuncios" for e in events)


# ---------------------------------------------------------------------------
# Histórico e retomar auditoria interrompida
# ---------------------------------------------------------------------------


def test_find_resumable_audit_id_is_none_when_domain_was_never_audited(tmp_path):
    assert find_resumable_audit_id(tmp_path, "example.pt") is None


def test_find_resumable_audit_id_is_none_when_no_checkpoints_exist(tmp_path):
    (tmp_path / "example.pt" / "20260101T000000Z").mkdir(parents=True)
    assert find_resumable_audit_id(tmp_path, "example.pt") is None


def test_find_resumable_audit_id_picks_the_most_recently_touched_run(tmp_path):
    import time

    older = tmp_path / "example.pt" / "20260101T000000Z" / "checkpoints"
    older.mkdir(parents=True)
    (older / "crawl.json").write_text("{}", encoding="utf-8")

    time.sleep(0.01)

    newer = tmp_path / "example.pt" / "20260102T000000Z" / "checkpoints"
    newer.mkdir(parents=True)
    (newer / "crawl.json").write_text("{}", encoding="utf-8")

    assert find_resumable_audit_id(tmp_path, "example.pt") == "20260102T000000Z"


def test_load_history_save_and_delete_round_trip(tmp_path):
    assert load_history(tmp_path) == []

    from auditor.pipeline import _update_history_index

    report = {"meta": {"domain": "example.pt", "audited_at": "2026-01-01T00:00:00Z", "communication_score": 55, "business_model": "leads"}}
    _update_history_index(tmp_path, "example.pt", "run-1", report)

    history = load_history(tmp_path)
    assert len(history) == 1
    assert history[0]["audit_id"] == "run-1"

    run_dir = tmp_path / "example.pt" / "run-1"
    run_dir.mkdir(parents=True)
    (run_dir / "audit.json").write_text(json.dumps(report), encoding="utf-8")

    assert load_saved_audit(tmp_path, "example.pt", "run-1")["meta"]["domain"] == "example.pt"
    assert load_saved_audit(tmp_path, "example.pt", "missing") is None

    assert delete_saved_audit(tmp_path, "example.pt", "run-1") is True
    assert not run_dir.exists()
    assert load_history(tmp_path) == []
    assert delete_saved_audit(tmp_path, "example.pt", "run-1") is False


def test_load_history_recovers_from_a_corrupted_index_json(tmp_path):
    """Um index.json corrompido (ex.: processo morto a meio de uma escrita anterior) nunca
    deve rebentar o histórico nem impedir que auditorias futuras lá fiquem registadas - trata-
    se como se o histórico estivesse vazio, em vez de deixar subir um JSONDecodeError em bruto
    (o mesmo tipo de falha corrigido no cache do crawler e nos checkpoints)."""
    from auditor.pipeline import _update_history_index

    index_path = tmp_path / "index.json"
    index_path.write_text("isto não é JSON válido {", encoding="utf-8")

    assert load_history(tmp_path) == []

    report = {"meta": {"domain": "example.pt", "audited_at": "2026-01-01T00:00:00Z", "communication_score": 55, "business_model": "leads"}}
    _update_history_index(tmp_path, "example.pt", "run-1", report)

    history = load_history(tmp_path)
    assert len(history) == 1
    assert history[0]["audit_id"] == "run-1"


def test_load_saved_audit_returns_none_for_a_corrupted_audit_json(tmp_path):
    run_dir = tmp_path / "example.pt" / "run-1"
    run_dir.mkdir(parents=True)
    (run_dir / "audit.json").write_text("isto não é JSON válido {", encoding="utf-8")

    assert load_saved_audit(tmp_path, "example.pt", "run-1") is None


def test_update_history_index_writes_atomically_leaving_no_tmp_file_behind(tmp_path):
    from auditor.pipeline import _update_history_index

    report = {"meta": {"domain": "example.pt", "audited_at": "2026-01-01T00:00:00Z", "communication_score": 55, "business_model": "leads"}}
    _update_history_index(tmp_path, "example.pt", "run-1", report)

    assert (tmp_path / "index.json").exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_run_audit_sync_dry_run_prints_the_plan_without_running(capsys):
    run_audit_sync("example.pt", only=["crawl", "tracking"], dry_run=True)
    out = capsys.readouterr().out
    assert "crawl, tracking" in out
    assert "example.pt" in out
