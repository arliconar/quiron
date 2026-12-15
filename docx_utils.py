"""
Utilidades para extracción, paginación lógica y anotación nativa en documentos Word (.docx).
Soporta resaltado de texto exacto (preservando formato) y comentarios nativos de Word
con autor configurable mediante python-docx >= 1.2.0.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from docx.text.run import Run

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def get_all_docx_paragraphs(doc: Document) -> List[Paragraph]:
    """
    Devuelve una lista secuencial de todos los párrafos del documento,
    incluyendo los del cuerpo principal y los contenidos en tablas (en orden de aparición).
    """
    paragraphs: List[Paragraph] = []
    seen_elements = set()

    def _collect_from_table(table):
        for row in table.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    if id(p._p) not in seen_elements:
                        seen_elements.add(id(p._p))
                        paragraphs.append(p)
                for nested_t in cell.tables:
                    _collect_from_table(nested_t)

    # Recorrer hijos directos del body para mantener el orden real de párrafos y tablas
    body = doc.element.body
    para_map = {p._p: p for p in doc.paragraphs}
    table_map = {t._tbl: t for t in doc.tables}

    for child in body:
        if child in para_map:
            p = para_map[child]
            if id(p._p) not in seen_elements:
                seen_elements.add(id(p._p))
                paragraphs.append(p)
        elif child in table_map:
            _collect_from_table(table_map[child])

    return paragraphs


def _paragraph_has_page_break_before(paragraph: Paragraph) -> bool:
    """Detecta si el párrafo inicia explícitamente una nueva página."""
    if paragraph.paragraph_format.page_break_before:
        return True
    p_el = paragraph._p
    # Word guarda saltos renderizados en <w:lastRenderedPageBreak/>
    if p_el.find(f".//{{{W_NS}}}lastRenderedPageBreak") is not None:
        return True
    return False


def _paragraph_has_page_break_after(paragraph: Paragraph) -> bool:
    """Detecta si el párrafo contiene un salto de página manual <w:br w:type='page'/>."""
    p_el = paragraph._p
    for br in p_el.findall(f".//{{{W_NS}}}br"):
        if br.get(qn("w:type")) == "page":
            return True
    return False


def split_docx_into_pages(
    doc: Document, words_per_page: int = 380
) -> Tuple[List[str], Dict[int, List[int]], Dict[int, int], List[Paragraph]]:
    """
    Divide los párrafos del documento .docx en páginas lógicas.
    Prioriza los saltos de página reales/renderizados de Word (`lastRenderedPageBreak` y
    `<w:br w:type='page'/>`). Si el archivo no contiene marcadores de salto de página,
    agrupa por conteo aproximado de palabras (~380 palabras por página).

    Returns:
        pages_text_list: Lista de textos por página (índice base 0).
        page_paragraphs_map: {page_idx_0: [para_idx, ...]}.
        para_to_page: {para_idx: page_num_1}.
        all_paragraphs: Lista completa de objetos Paragraph.
    """
    all_paragraphs = get_all_docx_paragraphs(doc)
    if not all_paragraphs:
        return [], {}, {}, []

    has_word_breaks = any(
        _paragraph_has_page_break_before(p) or _paragraph_has_page_break_after(p)
        for p in all_paragraphs
    )

    page_paragraphs_map: Dict[int, List[int]] = {}
    para_to_page: Dict[int, int] = {}

    current_page = 0
    current_words = 0

    for idx, p in enumerate(all_paragraphs):
        txt = p.text.strip()

        if has_word_breaks:
            if idx > 0 and _paragraph_has_page_break_before(p):
                if current_page in page_paragraphs_map:
                    current_page += 1
        else:
            w_count = len(txt.split())
            if current_words > 0 and (current_words + w_count > words_per_page):
                current_page += 1
                current_words = 0
            current_words += w_count

        page_paragraphs_map.setdefault(current_page, []).append(idx)
        para_to_page[idx] = current_page + 1

        if has_word_breaks and _paragraph_has_page_break_after(p):
            current_page += 1

    total_pages = max(page_paragraphs_map.keys()) + 1 if page_paragraphs_map else 0
    pages_text_list: List[str] = []
    for p_idx in range(total_pages):
        p_indices = page_paragraphs_map.get(p_idx, [])
        lines = [all_paragraphs[i].text.strip() for i in p_indices if all_paragraphs[i].text.strip()]
        pages_text_list.append("\n".join(lines))

    return pages_text_list, page_paragraphs_map, para_to_page, all_paragraphs


def extract_docx_full_text(docx_path: str | Path) -> str:
    """Extrae el texto completo de un archivo .docx (útil para guías/manuales)."""
    doc = Document(str(docx_path))
    pages_text_list, _, _, _ = split_docx_into_pages(doc)
    return "\n\n".join(t for t in pages_text_list if t)


def _clone_run_element_with_text(run_el, new_text: str):
    """Crea un elemento <w:r> clonando únicamente el formato (<w:rPr>) y asignando nuevo texto."""
    new_r = OxmlElement("w:r")
    rpr = run_el.find(qn("w:rPr"))
    if rpr is not None:
        new_r.append(copy.deepcopy(rpr))
    t_el = OxmlElement("w:t")
    t_el.set(XML_SPACE, "preserve")
    t_el.text = new_text
    new_r.append(t_el)
    return new_r


def _find_span_in_text(full_text: str, target_text: str) -> Optional[Tuple[int, int]]:
    """
    Busca `target_text` en `full_text` retornando (start, end).
    Intenta coincidencia exacta, luego insensible a mayúsculas y finalmente por espacios normalizados.
    """
    if not full_text or not target_text:
        return None

    # 1. Coincidencia exacta
    pos = full_text.find(target_text)
    if pos != -1:
        return pos, pos + len(target_text)

    # 2. Insensible a mayúsculas
    pos = full_text.lower().find(target_text.lower())
    if pos != -1:
        return pos, pos + len(target_text)

    # 3. Coincidencia flexible de espacios
    words = [re.escape(w) for w in target_text.split() if w]
    if words:
        pattern = r"\s+".join(words)
        m = re.search(pattern, full_text, flags=re.IGNORECASE)
        if m:
            return m.start(), m.end()

    return None


def compute_initials(author: str) -> str:
    """Genera iniciales cortas a partir del nombre del autor (vacío si no hay autor)."""
    cleaned = (author or "").strip()
    if not cleaned:
        return ""
    parts = [re.sub(r"[^\w]", "", w) for w in cleaned.split()]
    letters = [p[0].upper() for p in parts if p]
    return "".join(letters[:3])


def highlight_and_comment_in_paragraph(
    doc: Document,
    paragraph: Paragraph,
    target_text: str,
    comment_text: str,
    author: str = "Quirón",
    initials: Optional[str] = None,
    highlight_color: WD_COLOR_INDEX = WD_COLOR_INDEX.YELLOW,
    fallback_whole_paragraph: bool = False,
) -> bool:
    """
    Resalta `target_text` dentro de `paragraph` preservando el formato original de los runs
    y adjunta un comentario nativo de Word con autor `author`.

    Retorna True si se aplicó la anotación, False si no se encontró el texto y no hay fallback.
    """
    resolved_author = (author or "").strip()
    resolved_initials = compute_initials(resolved_author) if initials is None else initials

    runs = list(paragraph.runs)
    if not runs:
        return False

    full_text = "".join(r.text for r in runs)
    span = _find_span_in_text(full_text, target_text.strip()) if target_text else None

    if span is None:
        if not fallback_whole_paragraph:
            return False
        non_empty = [r for r in runs if r.text.strip()]
        if not non_empty:
            return False
        for r in non_empty:
            r.font.highlight_color = highlight_color
        doc.add_comment(runs=non_empty, text=comment_text, author=resolved_author, initials=resolved_initials)
        return True

    match_start, match_end = span
    matched_runs: List[Run] = []

    cursor = 0
    for r in runs:
        r_text = r.text
        r_len = len(r_text)
        r_start = cursor
        r_end = cursor + r_len
        cursor = r_end

        if r_len == 0 or r_end <= match_start or r_start >= match_end:
            continue

        if r_start >= match_start and r_end <= match_end:
            # El run completo cae dentro de la coincidencia
            matched_runs.append(r)
        else:
            # El run se solapa parcialmente: dividir en before / middle / after
            local_start = max(0, match_start - r_start)
            local_end = min(r_len, match_end - r_start)

            before_txt = r_text[:local_start]
            middle_txt = r_text[local_start:local_end]
            after_txt = r_text[local_end:]

            if before_txt:
                before_el = _clone_run_element_with_text(r._r, before_txt)
                r._r.addprevious(before_el)
            if after_txt:
                after_el = _clone_run_element_with_text(r._r, after_txt)
                r._r.addnext(after_el)

            r.text = middle_txt
            matched_runs.append(r)

    if not matched_runs:
        return False

    for mr in matched_runs:
        mr.font.highlight_color = highlight_color

    doc.add_comment(runs=matched_runs, text=comment_text, author=resolved_author, initials=resolved_initials)
    return True
