import pytest

from auditor.crawler import (
    PageData,
    _drop_foreign_language_duplicates,
    classify_page_type,
    crawl_site,
    normalize_url,
    page_priority,
    select_pages_for_analysis,
    should_skip_url,
)


def test_normalize_url_drops_query_string_fragment_and_trailing_slash():
    assert normalize_url("https://Example.com/Servicos/?utm_source=ads#topo") == "https://example.com/Servicos"
    assert normalize_url("https://example.com/") == "https://example.com/"


def test_should_skip_url_flags_files_and_private_areas():
    assert should_skip_url("https://example.com/catalogo.pdf")
    assert should_skip_url("https://example.com/carrinho")
    assert should_skip_url("https://example.com/wp-admin/edit.php")
    assert not should_skip_url("https://example.com/servicos/implantologia")


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://example.com/", "home"),
        ("https://example.com/servicos/implantologia", "servico"),
        ("https://example.com/precos", "precos"),
        ("https://example.com/sobre-nos", "sobre"),
        ("https://example.com/contacto", "contacto"),
        ("https://example.com/blog/artigo-1", "blog"),
        ("https://example.com/qualquer-coisa", "outro"),
        ("https://example.com/privacy-policy", "legal"),
        ("https://example.com/politica-de-privacidade", "legal"),
        ("https://example.com/termos-e-condicoes", "legal"),
    ],
)
def test_classify_page_type_from_url_keywords(url, expected):
    assert classify_page_type(url) == expected


def test_fast_priority_puts_institutional_pages_before_blog_and_legal():
    fast_order = sorted(["blog", "legal", "contacto", "sobre", "servico", "home"], key=lambda t: page_priority(t, fast=True))
    assert fast_order == ["home", "servico", "sobre", "contacto", "blog", "legal"]


def _page(page_id: str, url: str) -> PageData:
    return PageData(id=page_id, url=url, type=classify_page_type(url))


def test_drop_foreign_language_duplicates_removes_en_pages_that_have_a_pt_equivalent():
    pages = [
        _page("home", "https://example.pt/"),
        _page("en-home", "https://example.pt/en"),
        _page("servicos", "https://example.pt/servicos"),
        _page("en-servicos", "https://example.pt/en/servicos"),
    ]
    result = _drop_foreign_language_duplicates(pages)
    assert [p.id for p in result] == ["home", "servicos"]


def test_drop_foreign_language_duplicates_keeps_an_en_page_with_no_pt_equivalent():
    pages = [
        _page("home", "https://example.pt/"),
        _page("en-only", "https://example.pt/en/only-in-english"),
    ]
    result = _drop_foreign_language_duplicates(pages)
    assert [p.id for p in result] == ["home", "en-only"]


def test_drop_foreign_language_duplicates_handles_fr_de_es_and_respects_primary_languages():
    pages = [
        _page("home", "https://example.pt/"),
        _page("fr-home", "https://example.pt/fr"),
        _page("de-home", "https://example.pt/de"),
        _page("es-home", "https://example.pt/es"),
        _page("servicos", "https://example.pt/servicos"),
        _page("fr-servicos", "https://example.pt/fr/servicos"),
    ]
    result = _drop_foreign_language_duplicates(pages, languages=["pt"])
    assert [p.id for p in result] == ["home", "servicos"]


def test_drop_foreign_language_duplicates_never_treats_a_random_two_letter_path_as_a_language():
    pages = [
        _page("home", "https://example.pt/"),
        _page("ab-page", "https://example.pt/ab/something"),
    ]
    result = _drop_foreign_language_duplicates(pages)
    assert [p.id for p in result] == ["home", "ab-page"]  # "ab" não é um código de língua conhecido


def test_select_pages_for_analysis_excludes_legal_blog_and_newsletter():
    pages = [
        _page("home", "https://example.pt/"),
        _page("legal", "https://example.pt/politica-de-privacidade"),
        _page("blog-post", "https://example.pt/blog/noticia-1"),
        _page("blog-tag", "https://example.pt/blog/tag/ofertas"),
        _page("newsletter", "https://example.pt/newsletter"),
        _page("servicos", "https://example.pt/servicos"),
    ]
    result = select_pages_for_analysis(pages)
    assert {p.id for p in result} == {"home", "servicos"}


def test_select_pages_for_analysis_dedupes_by_title_and_content():
    a = PageData(id="a", url="https://example.pt/a", type="servico", title="Serviço X", main_text="Texto igual em ambas as páginas.")
    b = PageData(id="b", url="https://example.pt/a?utm=x", type="servico", title="Serviço X", main_text="Texto igual em ambas as páginas.")
    result = select_pages_for_analysis([a, b])
    assert len(result) == 1


def test_select_pages_for_analysis_caps_and_prioritises_institutional_pages():
    pages = [
        _page("faq", "https://example.pt/faq"),
        _page("contacto", "https://example.pt/contacto"),
        _page("sobre", "https://example.pt/sobre-nos"),
        _page("produto", "https://example.pt/produtos/x"),
        _page("servicos", "https://example.pt/servicos"),
        _page("home", "https://example.pt/"),
    ]
    result = select_pages_for_analysis(pages, max_analyzed_pages=3)
    assert len(result) == 3
    # home, servico e produto vêm antes de sobre/contacto/faq na prioridade de análise
    # (secção D.3: "home, serviços, produtos, sobre e contacto").
    assert {p.id for p in result} == {"home", "servicos", "produto"}


def test_select_pages_for_analysis_never_returns_empty_when_pages_exist():
    pages = [_page("legal", "https://example.pt/politica-de-privacidade")]
    result = select_pages_for_analysis(pages)
    assert len(result) == 1


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _build_site(root):
    _write(
        root / "index.html",
        """<!doctype html><html><head><title>Home</title>
        <meta name="description" content="Página inicial"></head>
        <body>
        <nav><a href="/servicos/">Serviços</a><a href="/sobre/">Sobre</a><a href="/contacto/">Contacto</a></nav>
        <h1>Bem-vindo</h1>
        <a href="/blog/artigo-1/">Ler o blog</a>
        <a href="/privado/painel/">Painel privado</a>
        <a href="/login/">Entrar</a>
        <footer><a href="/servicos/">Serviços</a></footer>
        </body></html>""",
    )
    _write(root / "robots.txt", "User-agent: *\nDisallow: /privado/\n")
    _write(
        root / "servicos" / "index.html",
        "<html><head><title>Serviços</title></head><body><h1>Os nossos serviços</h1></body></html>",
    )
    _write(
        root / "sobre" / "index.html",
        "<html><head><title>Sobre</title></head><body><h1>Sobre nós</h1></body></html>",
    )
    _write(
        root / "contacto" / "index.html",
        "<html><head><title>Contacto</title></head><body><h1>Fale connosco</h1></body></html>",
    )
    _write(
        root / "blog" / "artigo-1" / "index.html",
        "<html><head><title>Artigo</title></head><body><h1>Um artigo</h1></body></html>",
    )
    _write(
        root / "privado" / "painel" / "index.html",
        "<html><head><title>Privado</title></head><body><h1>Não deveria ser visitado</h1></body></html>",
    )
    _write(
        root / "login" / "index.html",
        "<html><head><title>Login</title></head><body><h1>Não deveria ser visitado</h1></body></html>",
    )


@pytest.mark.asyncio
async def test_crawl_discovers_pages_and_skips_private_and_disallowed_paths(make_site_server, tmp_path, browser):
    _build_site(tmp_path)
    base_url = make_site_server(tmp_path)

    result = await crawl_site(base_url, max_pages=10, delay_seconds=0, cache_dir=tmp_path / ".cache", browser=browser)

    urls = {p.url for p in result.pages}
    assert f"{base_url}/" in urls or any(u.rstrip("/") == base_url for u in urls)
    assert any(u.endswith("/servicos") for u in urls)
    assert any(u.endswith("/sobre") for u in urls)
    assert any(u.endswith("/contacto") for u in urls)
    assert any(u.endswith("/blog/artigo-1") for u in urls)
    assert not any("/privado/" in u for u in urls)
    assert not any("/login" in u for u in urls)

    types_by_url = {p.url: p.type for p in result.pages}
    home_url = next(u for u in urls if u.endswith("/") or u == base_url)
    assert types_by_url[home_url] == "home"


@pytest.mark.asyncio
async def test_crawl_respects_max_pages(make_site_server, tmp_path, browser):
    _build_site(tmp_path)
    base_url = make_site_server(tmp_path)

    result = await crawl_site(base_url, max_pages=2, delay_seconds=0, cache_dir=tmp_path / ".cache", browser=browser)

    assert len(result.pages) == 2


@pytest.mark.asyncio
async def test_crawl_caches_pages_to_disk(make_site_server, tmp_path, browser):
    _build_site(tmp_path)
    base_url = make_site_server(tmp_path)
    cache_dir = tmp_path / ".cache"

    await crawl_site(base_url, max_pages=10, delay_seconds=0, cache_dir=cache_dir, browser=browser)

    cached_files = list(cache_dir.rglob("*.json"))
    assert len(cached_files) > 0


@pytest.mark.asyncio
async def test_crawl_recovers_from_a_corrupted_or_outdated_cache_file(make_site_server, tmp_path, browser):
    """Um ficheiro de cache corrompido, ou escrito por uma versão antiga do PageData (ex.:
    depois de uma actualização que lhe mude a forma), nunca deve rebentar o crawl todo -
    deve ser tratado como cache miss e a página refeita ao vivo."""
    _build_site(tmp_path)
    base_url = make_site_server(tmp_path)
    cache_dir = tmp_path / ".cache"

    await crawl_site(base_url, max_pages=10, delay_seconds=0, cache_dir=cache_dir, browser=browser)
    cached_files = list(cache_dir.rglob("*.json"))
    assert cached_files

    for f in cached_files:
        f.write_text("isto não é JSON válido {", encoding="utf-8")

    result = await crawl_site(base_url, max_pages=10, delay_seconds=0, cache_dir=cache_dir, browser=browser)
    assert len(result.pages) > 0
    assert result.errors == []


@pytest.mark.asyncio
async def test_crawl_extracts_structured_content(make_site_server, tmp_path, browser):
    _write(
        tmp_path / "index.html",
        """<!doctype html><html><head><meta charset="utf-8"><title>Clínica X</title>
        <meta name="description" content="Clínica de excelência">
        <script type="application/ld+json">{"@type": "MedicalClinic", "name": "Clínica X"}</script>
        </head>
        <body class="wp-content">
        <nav><a href="/nav-link/">Nav</a></nav>
        <h1>Título principal</h1>
        <h2>Subtítulo</h2>
        <p>Consulta a partir de 49€ por sessão. Contacte-nos: geral@clinicax.pt</p>
        <div class="testimonial">Adorei o atendimento, recomendo!</div>
        <form><input type="text" name="nome" placeholder="O seu nome"><input type="submit" value="Enviar"></form>
        <button class="btn">Marcar consulta</button>
        <footer>Rodapé não deve entrar no texto principal</footer>
        </body></html>""",
    )
    base_url = make_site_server(tmp_path)

    result = await crawl_site(base_url, max_pages=1, delay_seconds=0, cache_dir=tmp_path / ".cache", browser=browser)

    page = result.pages[0]
    assert page.title == "Clínica X"
    assert page.meta_description == "Clínica de excelência"
    assert page.h1 == ["Título principal"]
    assert page.h2 == ["Subtítulo"]
    assert "Marcar consulta" in page.ctas
    assert page.forms[0]["field_count"] == 1
    assert any("Adorei" in t for t in page.testimonials)
    assert "49€" in page.prices or "49€" in "".join(page.prices)
    assert page.contacts.get("email") == "geral@clinicax.pt"
    assert "MedicalClinic" in page.schema_types
    assert page.platform == "WordPress"
    assert "Rodapé" not in page.main_text
    assert "Nav" not in page.main_text
