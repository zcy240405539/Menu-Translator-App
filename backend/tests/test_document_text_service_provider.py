import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import document_text_service


def test_html_extraction_keeps_repeated_prices_in_distinct_items():
    html = """
    <h2>Breakfast</h2>
    <h3>First dish</h3><p>$14</p>
    <h3>Second dish</h3><p>$14</p>
    <footer><h3>Company</h3><a href="/privacy">Privacy</a></footer>
    """

    markdown = document_text_service._extract_html_markdown_fast(html)

    assert markdown.count("$14") == 2
    assert "Privacy" not in markdown


def test_html_extraction_omits_nested_links_navigation_and_signup_forms():
    html = '''
    <ul><li><a data-target="#breakfast">Breakfast</a></li></ul>
    <h1>Breakfast</h1><p>Start your day with our delicious breakfast favorites.</p>
    <a href="/dish"><div><h3>Family meal for 4</h3><p>$49</p></div></a>
    <div class="render-form"><p>Sign up for offers</p><form><label>First Name</label></form></div>
    '''
    markdown = document_text_service._extract_html_markdown_fast(html)
    assert markdown.count("Family meal for 4") == 1
    assert markdown.count("Breakfast") == 1
    assert "$49" in markdown
    assert "Sign up" not in markdown
    assert "First Name" not in markdown


def test_pdf_auto_prefers_document_ai(monkeypatch=None):
    calls = []

    def set_attr(name, value):
        if monkeypatch:
            monkeypatch.setattr(document_text_service, name, value)
        else:
            setattr(document_text_service, name, value)

    set_attr("_document_ai_configured", lambda: True)
    set_attr("_pdf_document_ai_markdown", lambda *args, **kwargs: calls.append("document_ai") or "doc ai text")
    set_attr("_pdf_vision_markdown", lambda *args, **kwargs: calls.append("openrouter") or "openrouter text")
    set_attr("_pdf_google_vision_markdown", lambda *args, **kwargs: calls.append("google_vision") or "google vision text")
    set_attr("_pdf_text_layer_markdown", lambda *args, **kwargs: calls.append("text_layer") or "text layer")

    assert document_text_service.extract_markdown_from_pdf_bytes(b"%PDF", document_provider="auto") == "doc ai text"
    assert calls == ["document_ai"]


def test_pdf_openrouter_vision_is_explicit(monkeypatch=None):
    calls = []

    def set_attr(name, value):
        if monkeypatch:
            monkeypatch.setattr(document_text_service, name, value)
        else:
            setattr(document_text_service, name, value)

    set_attr("_pdf_vision_markdown", lambda *args, **kwargs: calls.append("openrouter") or "openrouter text")
    set_attr("_pdf_text_layer_markdown", lambda *args, **kwargs: calls.append("text_layer") or "text layer")

    assert (
        document_text_service.extract_markdown_from_pdf_bytes(
            b"%PDF",
            document_provider="openrouter_vision",
        )
        == "openrouter text"
    )
    assert calls == ["openrouter", "text_layer"]


def test_letter_spaced_pdf_text_uses_layout_ocr_only_when_widespread():
    spaced = "- S O U P S A L A D S\n" * 14
    normal = "- Tomato Soup 12\n" * 40

    assert document_text_service.pdf_text_needs_layout_ocr(spaced + normal)
    assert not document_text_service.pdf_text_needs_layout_ocr(spaced[:40] + normal)


if __name__ == "__main__":
    test_html_extraction_keeps_repeated_prices_in_distinct_items()
    test_pdf_auto_prefers_document_ai()
    test_pdf_openrouter_vision_is_explicit()
    print("document text provider checks passed")
