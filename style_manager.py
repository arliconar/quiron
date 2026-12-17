"""
Gestor de Estilos de Escritura (Voz del Revisor) para Quirón.
Permite:
  - Listar estilos portables en `estilos/` (.md, .txt, .docx).
  - Extraer muestras reales de escritura del usuario (incluyendo comentarios nativos
    escritos por el usuario en archivos .docx y .pdf previos).
  - Generar un perfil de estilo editable (.md) mediante el LLM configurado (CLI, API u Ollama).
  - Construir el bloque de instrucciones de estilo para inyectar en ortografía,
    revisión de contenido y evaluaciones con guía.
"""

from __future__ import annotations

import os
import re
from typing import List, Tuple

from llm_client import LLMClient, LLMConfig

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STYLES_DIR = os.path.join(BASE_DIR, "estilos")


STYLE_EXTRACTION_SYSTEM_PROMPT = (
    "Eres un especialista en estilometría y edición académica. "
    "Analizarás muestras reales de comentarios, dictámenes o textos escritos por un revisor/investigador "
    "y construirás una GUÍA DE ESTILO DE ESCRITURA concisa y accionable para que otro modelo redacte "
    "comentarios ortográficos, observaciones de contenido y respuestas a guías exactamente con la misma voz.\n\n"
    "ESTRUCTURA OBLIGATORIA DE SALIDA (en Markdown limpio):\n"
    "# Estilo de Escritura: <Nombre>\n\n"
    "## 1. Tono y Registro\n"
    "(Describe nivel de formalidad, trato al autor —usted/tú/impersonal—, grado de severidad o tono constructivo.)\n\n"
    "## 2. Estructura y Extensión Habitual\n"
    "(Cómo suele abrir y cerrar un comentario, si va directo al grano o explica con detalle, longitud promedio.)\n\n"
    "## 3. Vocabulario y Rasgos Distintivos\n"
    "(Expresiones, conectores, verbos o fórmulas frecuentes que caracterizan al autor.)\n\n"
    "## 4. Qué Evitar\n"
    "(Expresiones artificiales o de IA genérica que rompen la voz de este revisor.)\n\n"
    "## 5. Ejemplos Representativos (Few-Shot)\n"
    "(Incluye de 3 a 5 ejemplos breves reales o ligeramente anonimizados tomados directamente de las muestras.)\n\n"
    "REGLAS:\n"
    "- Basa tu análisis EXCLUSIVAMENTE en las muestras proporcionadas.\n"
    "- Mantén la guía clara y compacta (máximo ~500 palabras) para que sea efectiva como instrucción de sistema.\n"
    "- Devuelve únicamente el documento Markdown final, sin comentarios introductorios ni bloques de código."
)


def ensure_styles_dir() -> str:
    os.makedirs(STYLES_DIR, exist_ok=True)
    return STYLES_DIR


def list_styles() -> List[Tuple[str, str]]:
    """
    Lista los estilos (.md, .txt, .docx) disponibles en `estilos/`.
    Retorna lista de tuplas (nombre_visible, ruta_absoluta).
    """
    styles: List[Tuple[str, str]] = []
    if not os.path.isdir(STYLES_DIR):
        return styles
    for fname in sorted(os.listdir(STYLES_DIR)):
        if fname.startswith("~$"):
            continue
        ext = os.path.splitext(fname)[1].lower()
        if ext in (".md", ".txt", ".docx"):
            stem = os.path.splitext(fname)[0]
            label = stem.replace("_", " ").replace("-", " ").title()
            styles.append((label, os.path.join(STYLES_DIR, fname)))
    return styles


def _extract_docx_comments(docx_path: str, author_filter: str = "") -> List[str]:
    """Extrae los comentarios nativos de un archivo .docx (opcionalmente filtrados por autor)."""
    from docx import Document

    doc = Document(docx_path)
    filt = (author_filter or "").strip().lower()
    comments: List[str] = []
    for c in getattr(doc, "comments", []):
        author = (getattr(c, "author", "") or "").strip()
        text = (getattr(c, "text", "") or "").strip()
        if not text:
            continue
        if filt and filt not in author.lower():
            continue
        comments.append(text)
    return comments


def _extract_pdf_comments(pdf_path: str, author_filter: str = "") -> List[str]:
    """Extrae el texto de anotaciones/comentarios de un archivo .pdf (opcionalmente filtrados por autor)."""
    import pymupdf

    filt = (author_filter or "").strip().lower()
    comments: List[str] = []
    doc = pymupdf.open(pdf_path)
    try:
        for page in doc:
            for annot in page.annots() or []:
                info = annot.info or {}
                title = (info.get("title") or "").strip()
                content = (info.get("content") or "").strip()
                if not content:
                    continue
                if filt and filt not in title.lower():
                    continue
                comments.append(content)
    finally:
        doc.close()
    return comments


def extract_writing_samples(file_paths: List[str], author_filter: str = "") -> Tuple[str, int]:
    """
    Extrae muestras de escritura desde archivos .docx, .pdf, .md o .txt.
    En .docx y .pdf prioriza los comentarios nativos escritos por el revisor;
    si el archivo no contiene comentarios, extrae su texto completo.

    Returns:
        (texto_muestras, total_bloques_extraidos)
    """
    blocks: List[str] = []
    for path in file_paths:
        if not path or not os.path.exists(path):
            continue
        lower = path.lower()
        fname = os.path.basename(path)

        if lower.endswith(".docx"):
            native_comments = _extract_docx_comments(path, author_filter=author_filter)
            if native_comments:
                blocks.append(f"=== Comentarios extraídos de {fname} ===")
                for idx, c in enumerate(native_comments, 1):
                    blocks.append(f"[Comentario {idx}] {c}")
            else:
                from docx_utils import extract_docx_full_text
                txt = extract_docx_full_text(path).strip()
                if txt:
                    blocks.append(f"=== Texto de muestra de {fname} ===\n{txt}")
        elif lower.endswith(".pdf"):
            native_comments = _extract_pdf_comments(path, author_filter=author_filter)
            if native_comments:
                blocks.append(f"=== Comentarios extraídos de {fname} ===")
                for idx, c in enumerate(native_comments, 1):
                    blocks.append(f"[Comentario {idx}] {c}")
            else:
                import pymupdf
                doc = pymupdf.open(path)
                try:
                    txt = "\n\n".join((p.get_text("text") or "").strip() for p in doc if (p.get_text("text") or "").strip())
                finally:
                    doc.close()
                if txt:
                    blocks.append(f"=== Texto de muestra de {fname} ===\n{txt}")
        else:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                txt = f.read().strip()
            if txt:
                blocks.append(f"=== Muestra de {fname} ===\n{txt}")

    combined = "\n\n".join(blocks).strip()
    # Limitar tamaño para no saturar el contexto del LLM
    if len(combined) > 35000:
        combined = combined[:35000] + "\n\n[... muestras truncadas por longitud ...]"
    return combined, len(blocks)


def sanitize_style_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w\s-]", "", (name or "").strip(), flags=re.UNICODE)
    cleaned = re.sub(r"[\s-]+", "_", cleaned).strip("_").lower()
    return cleaned or "mi_estilo"


def generate_style_profile(
    sample_paths: List[str],
    style_name: str,
    llm_config: LLMConfig,
    author_filter: str = "",
) -> Tuple[str, str]:
    """
    Genera un archivo `estilos/<style_name>.md` a partir de las muestras proporcionadas
    usando el LLM configurado.

    Returns:
        (ruta_archivo_generado, contenido_markdown)
    """
    samples_text, count = extract_writing_samples(sample_paths, author_filter=author_filter)
    if not samples_text or count == 0:
        raise ValueError(
            "No se encontraron muestras de texto ni comentarios en los archivos seleccionados"
            + (f" para el autor '{author_filter}'." if author_filter.strip() else ".")
        )

    user_prompt = (
        f"Nombre del perfil de estilo: {style_name.strip() or 'Mi Estilo'}\n\n"
        f"=== MUESTRAS REALES DEL REVISOR ===\n{samples_text}"
    )

    client = LLMClient(llm_config)
    generated = client.generate(
        prompt=user_prompt,
        system_prompt=STYLE_EXTRACTION_SYSTEM_PROMPT,
        temperature=0.2,
        context_label="Generador de Estilo",
    ).strip()

    if not generated:
        raise RuntimeError(f"No se obtuvo respuesta del modelo ({llm_config.display_name}) al generar el estilo.")

    ensure_styles_dir()
    filename = f"{sanitize_style_filename(style_name)}.md"
    out_path = os.path.join(STYLES_DIR, filename)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(generated)

    return out_path, generated


def build_style_instruction_block(style_text: str) -> str:
    """Construye el bloque de instrucciones de estilo para inyectar en cualquier prompt."""
    cleaned = (style_text or "").strip()
    if not cleaned:
        return ""
    return (
        "[ESTILO DE REDACCIÓN DEL REVISOR — OBLIGATORIO]\n"
        "Redacta todas tus explicaciones, comentarios y respuestas siguiendo fielmente el estilo de escritura "
        "descrito a continuación (tono, vocabulario, estructura y extensión). Evita frases genéricas de IA "
        "y escribe como lo haría este revisor (sin alterar la precisión técnica ni las reglas de formato/JSON):\n\n"
        f"{cleaned}"
    )
