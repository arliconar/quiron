"""
Sistema Automatizado de Revisión de Tesis en PDF con Agentes Especializados
Integración con antigravity-cli (`agy`) en la PC del usuario.
==========================================================================
Módulos:
1. PdfStructuredExtractor: Extracción tipográfica y espacial con PyMuPDF.
2. SectionSplitter: Segmentación semántica por coordenadas y solapamiento.
3. BaseAgyReviewer & Agentes: Ejecución de prompts LLM vía `agy -p`.
4. PdfAnnotator: Inyección visual con fallback por bbox y compresión limpia.
"""

from __future__ import annotations

import os
import json
import logging
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

try:
    import pymupdf as fitz  # PyMuPDF
except ImportError:
    try:
        import fitz
    except ImportError:
        fitz = None

# Configuración de Logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("ThesisReviewer-AGY")


# ============================================================================
# CONTRATOS DE DATOS (ReviewSchema)
# ============================================================================

ReviewCategory = Literal[
    "coherencia_objetivos",
    "rigor_metodologico",
    "validacion_resultados",
    "formalismo_tecnico",
]

ReviewSeverity = Literal["sugerencia", "observacion", "critica"]


@dataclass
class ReviewComment:
    """
    Contrato unificado de hallazgos emitidos por agentes revisores.
    Todo agente LLM orquestado por `agy` debe cumplir obligatoriamente esta estructura.
    """
    target_id: str
    page: int  # Base 1
    quote: str
    reviewer_name: str
    category: ReviewCategory
    severity: ReviewSeverity
    comment: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @property
    def location_label(self) -> str:
        """Convierte identificadores técnicos como P01-B02 en 'Página 1, párrafo 3' o 'Página 1, figura 1'."""
        m_img = re.search(r"P(\d+)-IMG(\d+)", self.target_id)
        if m_img:
            p_num = int(m_img.group(1))
            img_num = int(m_img.group(2)) + 1
            return f"Página {p_num}, figura {img_num}"

        m_block = re.search(r"P(\d+)-B(\d+)", self.target_id)
        if m_block:
            p_num = int(m_block.group(1))
            parr_num = int(m_block.group(2)) + 1
            return f"Página {p_num}, párrafo {parr_num}"

        return f"Página {self.page}"


@dataclass
class TextBlockMetadata:
    """Metadatos tipográficos y espaciales de cada bloque de texto extraído."""
    target_id: str
    page: int  # Base 1
    block_idx: int  # Base 0 por página
    bbox: Tuple[float, float, float, float]  # [x0, y0, x1, y2]
    text: str
    avg_font_size: float
    max_font_size: float
    is_bold: bool
    is_heading_candidate: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Section:
    """Segmento semántico canónico delimitado espacialmente."""
    canonical_name: str
    heading_title: str
    start_page: int
    start_y0: float
    blocks: List[TextBlockMetadata] = field(default_factory=list)
    overlap_blocks: List[TextBlockMetadata] = field(default_factory=list)

    @property
    def full_text(self) -> str:
        """Texto propio de la sección con formato [P{page}-B{block_idx}] {texto}."""
        lines = [f"[{b.target_id}] {b.text}" for b in self.blocks]
        return "\n".join(lines)

    @property
    def context_text(self) -> str:
        """Texto con overlap contextual previo + contenido de la sección."""
        chunks: List[str] = []
        if self.overlap_blocks:
            chunks.append("--- CONTEXTO PREVIO (SOLAPAMIENTO DE LA SECCIÓN ANTERIOR) ---")
            chunks.extend(f"[{b.target_id}] {b.text}" for b in self.overlap_blocks)
            chunks.append("--- INICIO SECCIÓN AUDITADA ---")
        chunks.extend(f"[{b.target_id}] {b.text}" for b in self.blocks)
        return "\n".join(chunks)


# ============================================================================
# CLIENTE WRAPPER PARA ANTIGRAVITY-CLI (`agy`)
# ============================================================================

class AgyClient:
    """
    Wrapper unificado para interactuar con el LLM configurado:
      - Si se recibe `llm_config` (CLI, API Directa u Ollama), delega en `LLMClient`.
      - De lo contrario, usa `antigravity-cli` (`agy`) instalado en la PC.
    """

    def __init__(self, cli_command: str = "agy", timeout_seconds: int = 120, model: str = "", llm_config: Any = None):
        self.cli_command = cli_command
        self.timeout_seconds = timeout_seconds
        self.model = model
        self.llm_config = llm_config
        self._unified_client = None
        if llm_config is not None:
            from llm_client import LLMClient
            self._unified_client = LLMClient(llm_config)
            self.is_installed = self._unified_client.is_available()
        else:
            self.is_installed = self._check_installation()

    def _check_installation(self) -> bool:
        """Verifica si `agy` está disponible en el PATH del sistema."""
        path_bin = shutil.which(self.cli_command)
        if path_bin:
            logger.info("antigravity-cli detectado en el sistema: %s", path_bin)
            return True
        logger.warning(
            "No se encontró el ejecutable '%s' en el PATH del sistema. "
            "Asegúrate de que antigravity-cli esté instalado y accesible.",
            self.cli_command
        )
        return False

    def query(self, prompt: str) -> str:
        """
        Ejecuta la consulta al LLM configurado (CLI, API Directa u Ollama) y retorna el texto.
        """
        if self._unified_client is not None:
            out = self._unified_client.generate(prompt, temperature=0.2, context_label="Revisor Contenido")
            if not out:
                raise RuntimeError(f"Sin respuesta desde {self.llm_config.display_name}")
            return out

        if not self.is_installed:
            raise RuntimeError(
                f"antigravity-cli ('{self.cli_command}') no está instalado o no se encuentra en el PATH."
            )

        # Si el prompt es muy largo (> 2000 caracteres), usar archivo temporal para Windows CLI
        temp_file = None
        prompt_arg = prompt
        if len(prompt) > 2000:
            import tempfile
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, suffix=".txt") as tf:
                tf.write(prompt)
                temp_file = tf.name
            prompt_arg = (
                f"Lee atentamente el archivo completo en: {temp_file}\n"
                f"Sigue todas las instrucciones y reglas descritas en dicho archivo y genera tu respuesta."
            )

        cmd = [self.cli_command, "--dangerously-skip-permissions"]
        if self.model:
            cmd.extend(["--model", self.model])
        cmd.extend(["-p", prompt_arg])
        logger.debug("Invocando antigravity-cli: %s", " ".join(cmd[:2]))

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=self.timeout_seconds,
                check=False
            )
            if result.returncode != 0:
                err_msg = result.stderr.strip() or result.stdout.strip()
                if self.model and "invalid model selection" in err_msg.lower():
                    logger.warning("Modelo CLI '%s' no reconocido por agy. Reintentando con el modelo predeterminado...", self.model)
                    self.model = ""
                    fallback_cmd = [self.cli_command, "--dangerously-skip-permissions", "-p", prompt_arg]
                    result = subprocess.run(
                        fallback_cmd,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        timeout=self.timeout_seconds,
                        check=False
                    )
        except subprocess.TimeoutExpired as exc:
            logger.error("Tiempo de espera agotado al ejecutar '%s' (%ds)", self.cli_command, self.timeout_seconds)
            raise TimeoutError(f"antigravity-cli excedió el tiempo límite de {self.timeout_seconds}s") from exc
        except Exception as exc:
            logger.error("Error al invocar '%s': %s", self.cli_command, exc)
            raise
        finally:
            if temp_file and os.path.exists(temp_file):
                try:
                    os.remove(temp_file)
                except Exception:
                    pass

        if result.returncode != 0:
            err_msg = result.stderr.strip() or result.stdout.strip()
            logger.error("antigravity-cli falló con código %d: %s", result.returncode, err_msg)
            raise RuntimeError(f"Falla en antigravity-cli ({self.cli_command}): {err_msg}")

        return result.stdout.strip()

    def query_json_comments(
        self,
        system_prompt: str,
        reviewer_name: str,
        category: ReviewCategory,
        audited_text: str,
        context_text: Optional[str] = None
    ) -> List[ReviewComment]:
        """
        Estructura el prompt para que `agy` emita exclusivamente un array JSON
        cumpliendo el contrato ReviewComment, y lo deserializa de forma segura.
        """
        json_schema_desc = f"""[
  {{
    "target_id": "P1-B0",
    "page": 1,
    "quote": "frase textual exacta de la auditoria",
    "reviewer_name": "{reviewer_name}",
    "category": "{category}",
    "severity": "sugerencia" | "observacion" | "critica",
    "comment": "Explicacion detallada del problema y recomendacion tecnica de solucion"
  }}
]"""

        full_prompt = f"""[INSTRUCCIONES DE SISTEMA]
{system_prompt}

[REGLAS ESTRICTAS DE SALIDA]
1. Audita el texto proporcionado respetando los identificadores de bloque: [P{{pagina}}-B{{bloque}}].
2. Para cada problema detectado, extrae el target_id exacto (ej. P1-B0), el número de página como entero, y la quote textual idéntica a como aparece en el texto.
3. El campo 'category' DEBE ser estrictamente "{category}".
4. El campo 'reviewer_name' DEBE ser estrictamente "{reviewer_name}".
5. El campo 'severity' debe ser uno de: "sugerencia", "observacion", "critica".
6. IMPORTANTE: Devuelve ÚNICAMENTE un array JSON válido sin texto previo ni posterior, siguiendo este esquema:
{json_schema_desc}
Si no encuentras ningún problema, devuelve exactamente un array vacío: []
"""

        if context_text and context_text.strip():
            full_prompt += f"\n[CONTEXTO DE REFERENCIA (Capítulos o secciones previas)]\n{context_text.strip()}\n"

        full_prompt += f"\n[TEXTO A AUDITAR]\n{audited_text.strip()}\n"

        raw_output = self.query(full_prompt)
        return self._parse_comments(raw_output, default_reviewer=reviewer_name, default_category=category)

    @staticmethod
    def _parse_comments(
        raw_output: str,
        default_reviewer: str,
        default_category: ReviewCategory
    ) -> List[ReviewComment]:
        """Extrae y valida los objetos ReviewComment desde la respuesta de agy."""
        cleaned = raw_output.strip()
        if "```" in cleaned:
            m = re.search(r"```(?:json)?\s*(\[[\s\S]*?\])\s*```", cleaned)
            if m:
                cleaned = m.group(1).strip()
            else:
                cleaned = re.sub(r"^```(?:json)?|```$", "", cleaned, flags=re.MULTILINE).strip()

        json_match = re.search(r"\[[\s\S]*\]", cleaned)
        if not json_match:
            logger.warning("No se localizó un array JSON en la salida de agy. Salida: %s", raw_output[:150])
            return []

        try:
            data = json.loads(json_match.group(0))
        except json.JSONDecodeError as err:
            logger.error("Error al decodificar JSON devuelto por agy: %s", err)
            return []

        comments: List[ReviewComment] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                target_id = str(item.get("target_id", "P1-B0"))
                page = item.get("page")
                if not isinstance(page, int):
                    m_p = re.search(r"P(\d+)", target_id)
                    page = int(m_p.group(1)) if m_p else 1

                quote = str(item.get("quote", "")).strip()
                if not quote:
                    continue

                category = item.get("category", default_category)
                severity = item.get("severity", "observacion")
                if severity not in ("sugerencia", "observacion", "critica"):
                    severity = "observacion"

                comment_txt = str(item.get("comment", "")).strip()

                comments.append(ReviewComment(
                    target_id=target_id,
                    page=page,
                    quote=quote,
                    reviewer_name=str(item.get("reviewer_name", default_reviewer)),
                    category=category,  # type: ignore
                    severity=severity,  # type: ignore
                    comment=comment_txt
                ))
            except Exception as e:
                logger.warning("Error al procesar comentario individual de agy: %s", e)

        return comments


# ============================================================================
# MÓDULO 1: EXTRACTOR ESTRUCTURADO (PdfStructuredExtractor)
# ============================================================================

class PdfStructuredExtractor:
    """
    Recorre el documento PDF página por página extrayendo texto limpio,
    geometría (bbox) y propiedades tipográficas (tamaño y flags de negrita).
    """

    def __init__(self, bold_ratio_threshold: float = 0.4):
        self.bold_ratio_threshold = bold_ratio_threshold

    def extract(
        self, pdf_path: str | Path
    ) -> Tuple[str, Dict[str, Dict[str, Any]], List[TextBlockMetadata]]:
        """
        Genera:
        1. String etiquetado: [P{page}-B{block_idx}] {texto}
        2. metadata_index: Diccionario para mapeo inverso {target_id: {...}}
        3. text_blocks: Lista secuencial de objetos TextBlockMetadata
        """
        if fitz is None:
            raise ImportError("PyMuPDF (fitz) es requerido pero no está instalado.")

        pdf_file = Path(pdf_path)
        if not pdf_file.exists():
            raise FileNotFoundError(f"Archivo no encontrado: {pdf_file}")

        doc = fitz.open(pdf_file)
        total_pages = len(doc)
        labeled_lines: List[str] = []
        metadata_index: Dict[str, Dict[str, Any]] = {}
        all_blocks: List[TextBlockMetadata] = []

        try:
            for page_index in range(total_pages):
                page_num = page_index + 1  # Base 1
                page = doc[page_index]
                page_dict = page.get_text("dict")

                raw_blocks = page_dict.get("blocks", [])
                text_block_idx = 0

                # Extraer bloques de texto
                for raw_block in raw_blocks:
                    if raw_block.get("type", 0) != 0:
                        continue

                    block_text_lines: List[str] = []
                    font_sizes: List[float] = []
                    bold_spans = 0
                    total_spans = 0

                    for line in raw_block.get("lines", []):
                        line_parts = []
                        for span in line.get("spans", []):
                            txt = span.get("text", "").strip()
                            if not txt:
                                continue
                            line_parts.append(txt)

                            size = float(span.get("size", 10.0))
                            font_sizes.append(size)

                            flags = span.get("flags", 0)
                            font_name = span.get("font", "").lower()
                            is_bold = bool((flags & 16 != 0) or ("bold" in font_name) or ("black" in font_name))
                            if is_bold:
                                bold_spans += 1
                            total_spans += 1

                        if line_parts:
                            block_text_lines.append(" ".join(line_parts))

                    clean_text = " ".join(block_text_lines).strip()
                    clean_text = re.sub(r"\s+", " ", clean_text)
                    if not clean_text:
                        continue

                    target_id = f"P{page_num}-B{text_block_idx}"
                    bbox = tuple(float(c) for c in raw_block.get("bbox", (0.0, 0.0, 0.0, 0.0)))
                    avg_size = sum(font_sizes) / len(font_sizes) if font_sizes else 10.0
                    max_size = max(font_sizes) if font_sizes else 10.0
                    is_predominantly_bold = (bold_spans / total_spans >= self.bold_ratio_threshold) if total_spans else False

                    is_heading = (max_size >= 14.5) or (is_predominantly_bold and max_size >= 12.0)

                    block_meta = TextBlockMetadata(
                        target_id=target_id,
                        page=page_num,
                        block_idx=text_block_idx,
                        bbox=bbox,  # type: ignore
                        text=clean_text,
                        avg_font_size=round(avg_size, 2),
                        max_font_size=round(max_size, 2),
                        is_bold=is_predominantly_bold,
                        is_heading_candidate=is_heading,
                    )

                    all_blocks.append(block_meta)
                    metadata_index[target_id] = block_meta.to_dict()
                    labeled_lines.append(f"[{target_id}] {clean_text}")

                    text_block_idx += 1

        finally:
            doc.close()

        labeled_text = "\n".join(labeled_lines)
        logger.info(
            "Extracción finalizada: %d páginas analizadas, %d bloques procesados.",
            total_pages,
            len(all_blocks)
        )
        return labeled_text, metadata_index, all_blocks


# ============================================================================
# MÓDULO 2: SEGMENTADOR SEMÁNTICO HÍBRIDO (SectionSplitter)
# ============================================================================

class SectionSplitter:
    """
    Segmenta el documento en capítulos académicos reales y los agrupa
    en categorías canónicas para que cada Agente Sinodal audite sus áreas pertinentes.
    """

    CHAPTER_RE = re.compile(r"^(?:cap[íi]tulo\s+)?(\d+)\s+([A-ZÁÉÍÓÚ].*)", re.I)
    BOOK_SECTION_RE = re.compile(
        r"^(?:(?:cap[íi]tulo\s+)?(?:\d+(?:\.\d+)*|[IVXLCDM]+)[\.\):\-]?\s+)(.+)$",
        re.I,
    )

    CANONICAL_SECTIONS: Dict[str, List[re.Pattern]] = {
        "Planteamiento/Objetivos": [
            re.compile(r"(?:planteamiento|problem[aá]tica|justificaci[oó]n|hip[oó]tesis|objetivos?|introducci[oó]n)", re.I),
        ],
        "Marco Teórico/Estado del Arte": [
            re.compile(r"(?:marco\s+te[oó]rico|estado\s+del\s+arte|antecedentes|marco\s+conceptual|fundamentaci[oó]n)", re.I),
        ],
        "Metodología": [
            re.compile(r"(?:metodolog[ií]a|planeaci[oó]n|dise[ñn]o|requerimientos?|conceptos?|manufactura|an[aá]lisis\s+de\s+elementos\s+finitos|fea|materiales\s+y\s+m[eé]todos|modelo\s+matem[aá]tico|cinem[aá]tic|din[aá]mic|control|modos\s+deslizantes|identificaci[oó]n|interfaz|hmi)", re.I),
        ],
        "Resultados/Discusión": [
            re.compile(r"(?:resultados|an[aá]lisis\s+de\s+resultados|discusi[oó]n|pruebas|evaluaci[oó]n|conclusiones?|trabajo\s+futuro|recomendaciones?)", re.I),
        ],
    }

    BOOK_CANONICAL_SECTIONS: Dict[str, List[re.Pattern]] = {
        "Referencias": [
            re.compile(r"^(?:referencias(?:\s+bibliogr[aá]ficas)?|bibliograf[ií]a|fuentes\s+consultadas|obras\s+citadas|references|bibliography)\b", re.I),
        ],
        "Introducción/Enfoque": [
            re.compile(r"(?:resumen|abstract|introducci[oó]n|introduction|presentaci[oó]n|prop[oó]sito|objetivos?|objectives?|planteamiento|justificaci[oó]n|background)", re.I),
        ],
        "Cierre/Conclusiones": [
            re.compile(r"(?:resultados|results|hallazgos|findings|discusi[oó]n|discussion|conclusiones?|conclusions?|reflexiones\s+finales|consideraciones\s+finales|trabajo\s+futuro|future\s+work|perspectivas|recomendaciones?)", re.I),
        ],
        "Desarrollo/Argumentación": [
            re.compile(r"(?:marco\s+te[oó]rico|theoretical|estado\s+del\s+arte|state\s+of\s+the\s+art|related\s+work|antecedentes|fundamentos?|desarrollo|metodolog[ií]a|methodology|materials\s+and\s+methods|methods|propuesta|an[aá]lisis|analysis|caso\s+de\s+estudio|case\s+study|aplicaci[oó]n|modelo|dise[ñn]o|design|experiments?)", re.I),
        ],
    }

    def __init__(self, heading_min_size: float = 14.0, overlap_count: int = 2, doc_type: str = "estadia"):
        self.heading_min_size = heading_min_size
        self.overlap_count = overlap_count
        self.doc_type = doc_type

    def categorize_title(self, title: str) -> str:
        if self.doc_type in ("capitulo_libro", "custom_profile"):
            for canonical, patterns in self.BOOK_CANONICAL_SECTIONS.items():
                for pat in patterns:
                    if pat.search(title):
                        return canonical
            return "Desarrollo/Argumentación"

        for canonical, patterns in self.CANONICAL_SECTIONS.items():
            for pat in patterns:
                if pat.search(title):
                    return canonical
        return "Metodología"  # Los capítulos de desarrollo técnico caen naturalmente aquí

    def _split_book_chapter(self, blocks: List[TextBlockMetadata], body_font_base: float) -> List[Section]:
        """
        Segmenta un capítulo de libro en sus apartados internos (numerados o sin numerar).
        """
        detected_headings: List[Tuple[int, str, str, TextBlockMetadata]] = []

        for idx, block in enumerate(blocks):
            clean = block.text.strip()
            is_large = block.max_font_size >= self.heading_min_size
            is_bold_title = block.is_bold and (block.max_font_size >= body_font_base * 1.05)
            is_concise = 1 <= len(clean.split()) <= 16
            looks_like_heading = (block.is_heading_candidate or is_large or is_bold_title) and is_concise

            if not looks_like_heading:
                continue

            # Evitar falsos positivos de pies de figura/tabla
            if re.match(r"^(?:figura|fig\.|tabla|cuadro|gr[aá]fica|ecuaci[oó]n|fuente)\s*\d*", clean, re.I):
                continue

            m_num = self.BOOK_SECTION_RE.match(clean)
            matched_known = any(
                pat.search(clean)
                for patterns in self.BOOK_CANONICAL_SECTIONS.values()
                for pat in patterns
            )

            if m_num or matched_known or (block.is_heading_candidate and len(clean.split()) <= 12):
                title = m_num.group(1).strip() if m_num else clean
                canonical = self.categorize_title(title)
                detected_headings.append((idx, canonical, clean, block))
                logger.info(
                    "Apartado de capítulo detectado: '%s' -> %s [P%d]",
                    clean, canonical, block.page
                )

        if not detected_headings:
            fallback = Section(
                canonical_name="Desarrollo/Argumentación",
                heading_title="Capítulo Completo",
                start_page=blocks[0].page,
                start_y0=blocks[0].bbox[1],
                blocks=blocks,
            )
            return [fallback]

        sections: List[Section] = []
        # Si hay texto introductorio antes del primer encabezado (ej. título/resumen), conservarlo
        first_h_idx = detected_headings[0][0]
        if first_h_idx > 0:
            pre_blocks = blocks[:first_h_idx]
            sections.append(Section(
                canonical_name="Introducción/Enfoque",
                heading_title="Encabezado / Apertura del Capítulo",
                start_page=pre_blocks[0].page,
                start_y0=pre_blocks[0].bbox[1],
                blocks=pre_blocks,
            ))

        for h_idx, (start_idx, canonical_name, heading_title, heading_block) in enumerate(detected_headings):
            end_idx = detected_headings[h_idx + 1][0] if (h_idx + 1 < len(detected_headings)) else len(blocks)
            section_blocks = blocks[start_idx:end_idx]

            overlap: List[TextBlockMetadata] = []
            if start_idx > 0 and self.overlap_count > 0:
                overlap_start = max(0, start_idx - self.overlap_count)
                overlap = blocks[overlap_start:start_idx]

            sections.append(Section(
                canonical_name=canonical_name,
                heading_title=heading_title,
                start_page=heading_block.page,
                start_y0=heading_block.bbox[1],
                blocks=section_blocks,
                overlap_blocks=overlap,
            ))

        return sections

    def split(
        self, blocks: List[TextBlockMetadata]
    ) -> List[Section]:
        """
        Segmenta secuencialmente todos los capítulos o apartados del documento y asocia
        los bloques de texto correspondientes a cada uno.
        Retorna la lista ordenada de secciones detectadas.
        """
        if not blocks:
            return []

        body_sizes = [b.avg_font_size for b in blocks if not b.is_heading_candidate]
        body_font_base = (sum(body_sizes) / len(body_sizes)) if body_sizes else 11.0

        if self.doc_type in ("capitulo_libro", "custom_profile"):
            return self._split_book_chapter(blocks, body_font_base)

        detected_headings: List[Tuple[int, str, str, TextBlockMetadata]] = []
        expected_next_chap = 1

        for idx, block in enumerate(blocks):
            clean = block.text.strip()
            is_large = block.max_font_size >= self.heading_min_size
            is_bold_title = block.is_bold and (block.max_font_size >= body_font_base * 1.15)
            is_concise = len(clean.split()) <= 15

            if (is_large or is_bold_title) and is_concise:
                m = self.CHAPTER_RE.match(clean)
                if m:
                    chap_num_str = m.group(1)
                    if "." not in chap_num_str:
                        num = int(chap_num_str)
                        if num == expected_next_chap or (num > expected_next_chap and num <= expected_next_chap + 2):
                            title = m.group(2).strip()
                            # Verificar si el siguiente bloque es continuación del título
                            if idx + 1 < len(blocks):
                                next_b = blocks[idx + 1]
                                if next_b.page == block.page and next_b.max_font_size >= self.heading_min_size and len(next_b.text.split()) <= 10:
                                    title += " " + next_b.text.strip()

                            canonical = self.categorize_title(title)
                            full_heading = f"Capítulo {num}: {title}"
                            detected_headings.append((idx, canonical, full_heading, block))
                            logger.info(
                                "Capítulo detectado: '%s' -> %s [P%d, y0=%.1f]",
                                full_heading, canonical, block.page, block.bbox[1]
                            )
                            expected_next_chap = num + 1

        if not detected_headings:
            fallback = Section(
                canonical_name="General",
                heading_title="Documento Completo",
                start_page=blocks[0].page,
                start_y0=blocks[0].bbox[1],
                blocks=blocks,
            )
            return [fallback]

        sections: List[Section] = []
        for h_idx, (start_idx, canonical_name, heading_title, heading_block) in enumerate(detected_headings):
            end_idx = detected_headings[h_idx + 1][0] if (h_idx + 1 < len(detected_headings)) else len(blocks)
            section_blocks = blocks[start_idx:end_idx]

            overlap: List[TextBlockMetadata] = []
            if start_idx > 0 and self.overlap_count > 0:
                overlap_start = max(0, start_idx - self.overlap_count)
                overlap = blocks[overlap_start:start_idx]

            sections.append(Section(
                canonical_name=canonical_name,
                heading_title=heading_title,
                start_page=heading_block.page,
                start_y0=heading_block.bbox[1],
                blocks=section_blocks,
                overlap_blocks=overlap,
            ))

        return sections


# ============================================================================
# MÓDULO 3 (EXTENDIDO): AGENTES REVISORES CON AGY (ANTIGRAVITY-CLI)
# ============================================================================

class BaseAgyReviewer:
    """Clase base de agentes con invocación a antigravity-cli (`agy`)."""
    reviewer_name: str = "Base Reviewer"
    category: ReviewCategory = "formalismo_tecnico"
    system_prompt: str = ""

    def __init__(self, agy_client: Optional[AgyClient] = None):
        self.agy_client = agy_client or AgyClient()

    def evaluate(self, section_text: str, context_text: Optional[str] = None) -> List[ReviewComment]:
        """
        Ejecuta la revisión invocando antigravity-cli (`agy`). Si la sección es extensa,
        la divide en lotes de bloques (máximo ~50 bloques o ~15,000 caracteres por lote)
        para permitir que el modelo analice con rigurosidad y sin perder detalles.
        """
        if not section_text or not section_text.strip():
            return []

        if self.agy_client.is_installed:
            try:
                # Partir en bloques [P{n}-B{m}] si excede el tamaño razonable
                lines = section_text.splitlines()
                chunks: List[str] = []
                current_chunk: List[str] = []
                current_chars = 0

                for line in lines:
                    current_chunk.append(line)
                    current_chars += len(line) + 1
                    # Corte cada ~40 bloques o ~12,000 caracteres
                    if len(current_chunk) >= 40 or current_chars >= 12000:
                        chunks.append("\n".join(current_chunk))
                        current_chunk = []
                        current_chars = 0
                if current_chunk:
                    chunks.append("\n".join(current_chunk))

                all_results: List[ReviewComment] = []
                for idx, chunk in enumerate(chunks):
                    chunk_ctx = context_text
                    if len(chunks) > 1:
                        logger.info(
                            "[%s] Invocando agy para lote %d/%d (%d líneas)...",
                            self.reviewer_name, idx + 1, len(chunks), len(chunk.splitlines())
                        )
                    else:
                        logger.info("[%s] Invocando antigravity-cli ('agy')...", self.reviewer_name)

                    res = self.agy_client.query_json_comments(
                        system_prompt=self.system_prompt,
                        reviewer_name=self.reviewer_name,
                        category=self.category,
                        audited_text=chunk,
                        context_text=chunk_ctx
                    )
                    all_results.extend(res)
                return all_results
            except Exception as err:
                logger.warning("[%s] Falla en llamada a agy (%s). Usando motor heurístico local.", self.reviewer_name, err)

        return self._local_heuristic_evaluate(section_text, context_text)

    def _local_heuristic_evaluate(self, section_text: str, context_text: Optional[str] = None) -> List[ReviewComment]:
        """Motor heurístico de respaldo en caso de que agy no esté configurado en la máquina."""
        return []


class CoherenceReviewer(BaseAgyReviewer):
    """
    Agente 1: Coherencia y Objetivos.
    Entrada: Texto de Introducción, Planteamiento del Problema y Objetivos.
    """
    reviewer_name = "Agente Coherencia y Objetivos"
    category: ReviewCategory = "coherencia_objetivos"
    system_prompt = (
        "Eres un sinodal evaluador doctoral de ingeniería. Audita la alineación entre el "
        "Planteamiento del Problema y los Objetivos. Verifica que:\n"
        "1. Los objetivos específicos representen etapas técnicas medibles y reproducibles, "
        "no actividades ambiguas.\n"
        "2. El objetivo general resuelva directamente la problemática delimitada.\n"
        "Devuelve tus hallazgos usando el esquema JSON con category=\"coherencia_objetivos\"."
    )

    def _local_heuristic_evaluate(self, section_text: str, context_text: Optional[str] = None) -> List[ReviewComment]:
        comments: List[ReviewComment] = []
        rules = [
            (
                r"\b(comprender|estudiar|investigar|conocer|analizar\s+a\s+fondo)\b",
                "El objetivo específico utiliza verbos cognitivos no medibles ni verificables en ingeniería. "
                "Debe sustituirse por acciones técnicas concretas (ej. 'Modelar matemáticamente...', 'Implementar un algoritmo de...').",
                "critica"
            ),
            (
                r"\b(mejorar\s+la\s+eficiencia(?!\s+en\s+(?:al\s+menos\s+)?\d+))\b",
                "El objetivo general declara 'mejorar la eficiencia' de manera laxa sin fijar una métrica porcentual o cota cuantificable.",
                "observacion"
            ),
        ]
        for line in section_text.splitlines():
            m_block = re.match(r"\[(P\d+-B\d+)\]\s*(.*)", line)
            if not m_block:
                continue
            tid, text = m_block.group(1), m_block.group(2)
            page_num = int(re.search(r"P(\d+)", tid).group(1))

            for pat, exp, sev in rules:
                m = re.search(pat, text, re.I)
                if m:
                    comments.append(ReviewComment(
                        target_id=tid,
                        page=page_num,
                        quote=m.group(0),
                        reviewer_name=self.reviewer_name,
                        category=self.category,
                        severity=sev,  # type: ignore
                        comment=exp
                    ))
        return comments


class MethodologyReviewer(BaseAgyReviewer):
    """
    Agente 2: Rigor Metodológico y Diseño.
    Entrada: Contexto (Objetivos específicos extraídos) + Texto auditado (Metodología y Diseño Experimental).
    """
    reviewer_name = "Agente Rigor Metodológico y Diseño"
    category: ReviewCategory = "rigor_metodologico"
    system_prompt = (
        "Eres un revisor técnico de ingeniería aplicada. Audita el capítulo de METODOLOGÍA "
        "(tanto el texto como las figuras/diagramas/esquemas asociados) contrastándolo con los OBJETIVOS dados. Verifica que:\n"
        "1. Cada objetivo específico cuente con una técnica, modelo matemático, simulación "
        "o diseño experimental asociado.\n"
        "2. Se justifique la selección de componentes, sensores, tasas de muestreo y "
        "arquitecturas frente a alternativas estándar.\n"
        "3. Exista suficiente detalle para garantizar la reproducibilidad del experimento o prototipo.\n"
        "4. En las FIGURAS/DIAGRAMAS (bloques [P{p}-IMG{i}]): inspecciona visualmente el archivo PNG indicado y verifica "
        "que los diagramas de flujo, esquemas de hardware o arquitecturas sean legibles, contengan todas las etapas descritas "
        "en el texto, y no tengan elementos confusos o flechas sin destino.\n"
        "Devuelve tus hallazgos usando el esquema JSON con category=\"rigor_metodologico\"."
    )

    def _local_heuristic_evaluate(self, section_text: str, context_text: Optional[str] = None) -> List[ReviewComment]:
        comments: List[ReviewComment] = []
        rules = [
            (
                r"\b(sensores?\s+sin\s+especificar|frecuencia\s+arbitraria|tasa\s+de\s+muestreo\s+adecuada)\b",
                "Falta de justificación técnica en la instrumentación: no se especifica el modelo del sensor, margen de error "
                "ni la tasa de muestreo requerida para satisfacer el criterio de Nyquist-Shannon.",
                "critica"
            ),
            (
                r"\b(se\s+utiliz[oó]\s+python\s+por\s+comodidad|se\s+seleccion[oó]\s+por\s+su\s+facilidad)\b",
                "Criterio de diseño no ingenieril: justificar componentes por 'comodidad' o 'facilidad' es inadmisible en una tesis. "
                "Debe justificarse en función del tiempo de ciclo, soporte de librerías en tiempo real o consumo de recursos.",
                "observacion"
            ),
        ]
        for line in section_text.splitlines():
            m_block = re.match(r"\[(P\d+-B\d+)\]\s*(.*)", line)
            if not m_block:
                continue
            tid, text = m_block.group(1), m_block.group(2)
            page_num = int(re.search(r"P(\d+)", tid).group(1))

            for pat, exp, sev in rules:
                m = re.search(pat, text, re.I)
                if m:
                    comments.append(ReviewComment(
                        target_id=tid,
                        page=page_num,
                        quote=m.group(0),
                        reviewer_name=self.reviewer_name,
                        category=self.category,
                        severity=sev,  # type: ignore
                        comment=exp
                    ))
        return comments


class ResultsReviewer(BaseAgyReviewer):
    """
    Agente 3: Validación de Resultados y Discusión.
    Entrada: Contexto (Objetivos + Metodología resumida) + Texto auditado (Resultados, Análisis y Conclusiones).
    """
    reviewer_name = "Agente Validación de Resultados"
    category: ReviewCategory = "validacion_resultados"
    system_prompt = (
        "Eres un revisor de publicaciones IEEE/Elsevier. Audita los capítulos de RESULTADOS "
        "y CONCLUSIONES, inspeccionando tanto el texto como las figuras/gráficas de resultados asociadas. Verifica que:\n"
        "1. No existan afirmaciones cualitativas sin soporte cuantitativo (errores, tiempos "
        "de convergencia, métricas estadísticas).\n"
        "2. Se comparen los resultados con las soluciones citadas en el estado del arte.\n"
        "3. Las conclusiones deriven directamente de las pruebas mostradas y aborden "
        "el cumplimiento real de los objetivos.\n"
        "4. En las GRÁFICAS Y FIGURAS DE RESULTADOS (bloques [P{p}-IMG{i}]): inspecciona visualmente el archivo PNG correspondiente "
        "y comprueba que los ejes cartesianos tengan nombres de variables claras, unidades de medida normalizadas (ej. segundos, Voltios, %), "
        "que las curvas cuenten con leyendas/identificadores legibles, y que la tendencia gráfica realmente coincida con lo que el autor "
        "asegura en el texto (sin contradicciones visuales o sobreinterpretaciones).\n"
        "Devuelve tus hallazgos usando el esquema JSON con category=\"validacion_resultados\"."
    )

    def _local_heuristic_evaluate(self, section_text: str, context_text: Optional[str] = None) -> List[ReviewComment]:
        comments: List[ReviewComment] = []
        rules = [
            (
                r"\b(los\s+resultados\s+fueron\s+excelentes|demostr[oó]\s+un\s+rendimiento\s+muy\s+bueno|funciona\s+perfectamente)\b",
                "Afirmación cualitativa carente de validez científica. Es indispensable presentar métricas numéricas verificables "
                "(ej. error cuadrático medio, desviación típica, tiempo de respuesta con p < 0.05).",
                "critica"
            ),
            (
                r"\b(supera\s+a\s+los\s+m[eé]todos\s+existentes(?!\s+en\s+un))\b",
                "Ausencia de benchmarking: se afirma superioridad frente al estado del arte sin incluir tabla comparativa directa "
                "con las metodologías citadas como referencia.",
                "observacion"
            ),
        ]
        for line in section_text.splitlines():
            m_block = re.match(r"\[(P\d+-B\d+)\]\s*(.*)", line)
            if not m_block:
                continue
            tid, text = m_block.group(1), m_block.group(2)
            page_num = int(re.search(r"P(\d+)", tid).group(1))

            for pat, exp, sev in rules:
                m = re.search(pat, text, re.I)
                if m:
                    comments.append(ReviewComment(
                        target_id=tid,
                        page=page_num,
                        quote=m.group(0),
                        reviewer_name=self.reviewer_name,
                        category=self.category,
                        severity=sev,  # type: ignore
                        comment=exp
                    ))
        return comments


class TechnicalStyleReviewer(BaseAgyReviewer):
    """
    Agente 4: Formalismo Técnico y Estilo.
    Entrada: Cualquier sección del documento.
    """
    reviewer_name = "Agente Formalismo Técnico y Estilo"
    category: ReviewCategory = "formalismo_tecnico"
    system_prompt = (
        "Eres el revisor de estilo técnico para publicaciones de ingeniería. Verifica que:\n"
        "1. Las variables matemáticas en ecuaciones queden definidas en el texto adyacente.\n"
        "2. Se respete la notación del Sistema Internacional (SI) y el espaciado adecuado "
        "entre número y unidad (ej. 5 ms, no 5ms).\n"
        "3. Toda tabla o figura esté referenciada explícitamente en el cuerpo del texto.\n"
        "Devuelve tus hallazgos usando el esquema JSON con category=\"formalismo_tecnico\"."
    )

    def _local_heuristic_evaluate(self, section_text: str, context_text: Optional[str] = None) -> List[ReviewComment]:
        comments: List[ReviewComment] = []
        si_regex = re.compile(r"\b(\d+(?:\.\d+)?)(ms|kHz|MHz|GHz|Hz|V|mA|A|kg|cm|mm|km|s|min)\b")

        for line in section_text.splitlines():
            m_block = re.match(r"\[(P\d+-B\d+)\]\s*(.*)", line)
            if not m_block:
                continue
            tid, text = m_block.group(1), m_block.group(2)
            page_num = int(re.search(r"P(\d+)", tid).group(1))

            for m_si in si_regex.finditer(text):
                val, unit = m_si.group(1), m_si.group(2)
                bad_quote = m_si.group(0)
                comments.append(ReviewComment(
                    target_id=tid,
                    page=page_num,
                    quote=bad_quote,
                    reviewer_name=self.reviewer_name,
                    category=self.category,
                    severity="sugerencia",
                    comment=f"Violación de norma SI: debe existir un espacio inseparable entre el valor y su unidad "
                            f"(escribir '{val} {unit}' en lugar de '{bad_quote}').",
                ))

            if re.search(r"\b(?:en|la|esta)\s+figura\b", text, re.I) and not re.search(r"\bfigura\s+\d+", text, re.I):
                comments.append(ReviewComment(
                    target_id=tid,
                    page=page_num,
                    quote="figura",
                    reviewer_name=self.reviewer_name,
                    category=self.category,
                    severity="observacion",
                    comment="Referencia ambigua a ilustración. Toda figura debe numerarse y citarse explícitamente (ej. 'Figura 2.1').",
                ))

        return comments


class BookStructureReviewer(BaseAgyReviewer):
    """
    Agente Editorial 1 (Capítulo de Libro): Estructura, Enfoque y Coherencia Narrativa.
    """
    reviewer_name = "Revisor de Estructura y Coherencia"
    category: ReviewCategory = "coherencia_objetivos"
    system_prompt = (
        "Eres un dictaminador editorial de libros académicos y científicos. Audita la apertura, "
        "el enfoque y la coherencia estructural de un CAPÍTULO DE LIBRO. Verifica que:\n"
        "1. El propósito o tesis central del capítulo quede claramente delimitado desde la introducción.\n"
        "2. Exista una secuencia lógica y transiciones claras entre los apartados del capítulo.\n"
        "3. El alcance prometido en el resumen/introducción sea consistente con el desarrollo.\n"
        "Devuelve tus hallazgos usando el esquema JSON con category=\"coherencia_objetivos\"."
    )

    def _local_heuristic_evaluate(self, section_text: str, context_text: Optional[str] = None) -> List[ReviewComment]:
        comments: List[ReviewComment] = []
        rules = [
            (
                r"\b(en\s+este\s+cap[íi]tulo\s+se\s+hablar[aá]\s+de\s+todo|temas\s+varios|de\s+manera\s+general\s+se\s+ver[aá])\b",
                "El propósito del capítulo se plantea de forma demasiado ambigua o amplia. "
                "Conviene delimitar explícitamente el objetivo central, el alcance y la contribución específica del capítulo.",
                "observacion",
            ),
        ]
        for line in section_text.splitlines():
            m_block = re.match(r"\[(P\d+-B\d+)\]\s*(.*)", line)
            if not m_block:
                continue
            tid, text = m_block.group(1), m_block.group(2)
            page_num = int(re.search(r"P(\d+)", tid).group(1))
            for pat, exp, sev in rules:
                m = re.search(pat, text, re.I)
                if m:
                    comments.append(ReviewComment(
                        target_id=tid,
                        page=page_num,
                        quote=m.group(0),
                        reviewer_name=self.reviewer_name,
                        category=self.category,
                        severity=sev,  # type: ignore
                        comment=exp,
                    ))
        return comments


class BookContentDepthReviewer(BaseAgyReviewer):
    """
    Agente Editorial 2 (Capítulo de Libro): Rigor Conceptual, Argumentación y Profundidad Teórica.
    """
    reviewer_name = "Revisor de Rigor y Profundidad Teórica"
    category: ReviewCategory = "rigor_metodologico"
    system_prompt = (
        "Eres un árbitro académico (peer reviewer) de capítulos de libro arbitrados. "
        "Audita el desarrollo teórico, argumentativo y metodológico del capítulo. Verifica que:\n"
        "1. Las afirmaciones conceptuales o empíricas cuenten con sustento teórico, evidencia o citas pertinentes.\n"
        "2. Los conceptos clave se definan con precisión y sin contradicciones internas.\n"
        "3. Los ejemplos, casos de estudio o procedimientos descritos tengan profundidad y claridad expositiva.\n"
        "4. No existan saltos lógicos ni generalizaciones sin respaldo.\n"
        "Devuelve tus hallazgos usando el esquema JSON con category=\"rigor_metodologico\"."
    )

    def _local_heuristic_evaluate(self, section_text: str, context_text: Optional[str] = None) -> List[ReviewComment]:
        comments: List[ReviewComment] = []
        rules = [
            (
                r"\b(es\s+bien\s+sabido\s+que|todos\s+saben\s+que|obviamente|sin\s+lugar\s+a\s+dudas\s+es\s+el\s+mejor)\b",
                "Afirmación categórica sin sustento bibliográfico ni evidencia argumentativa. "
                "En un capítulo de libro académico conviene respaldar la aseveración con fuentes arbitradas o datos concretos.",
                "observacion",
            ),
        ]
        for line in section_text.splitlines():
            m_block = re.match(r"\[(P\d+-B\d+)\]\s*(.*)", line)
            if not m_block:
                continue
            tid, text = m_block.group(1), m_block.group(2)
            page_num = int(re.search(r"P(\d+)", tid).group(1))
            for pat, exp, sev in rules:
                m = re.search(pat, text, re.I)
                if m:
                    comments.append(ReviewComment(
                        target_id=tid,
                        page=page_num,
                        quote=m.group(0),
                        reviewer_name=self.reviewer_name,
                        category=self.category,
                        severity=sev,  # type: ignore
                        comment=exp,
                    ))
        return comments


class BookConclusionsReviewer(BaseAgyReviewer):
    """
    Agente Editorial 3 (Capítulo de Libro): Síntesis, Discusión y Conclusiones.
    """
    reviewer_name = "Revisor de Síntesis y Conclusiones"
    category: ReviewCategory = "validacion_resultados"
    system_prompt = (
        "Eres un editor científico evaluando el cierre, discusión y conclusiones de un CAPÍTULO DE LIBRO. Verifica que:\n"
        "1. Las conclusiones sinteticen las aportaciones reales desarrolladas en el capítulo y no introduzcan afirmaciones sin soporte.\n"
        "2. La discusión contraste los hallazgos o argumentos con la literatura previa pertinente.\n"
        "3. Se identifiquen claramente implicaciones, limitaciones o líneas futuras de estudio.\n"
        "Devuelve tus hallazgos usando el esquema JSON con category=\"validacion_resultados\"."
    )

    def _local_heuristic_evaluate(self, section_text: str, context_text: Optional[str] = None) -> List[ReviewComment]:
        comments: List[ReviewComment] = []
        rules = [
            (
                r"\b(los\s+resultados\s+fueron\s+excelentes|funciona\s+perfectamente|demuestra\s+definitivamente)\b",
                "Valoración cualitativa excesivamente categórica. Conviene matizar el alcance y respaldarlo con evidencia o argumentos específicos del capítulo.",
                "observacion",
            ),
        ]
        for line in section_text.splitlines():
            m_block = re.match(r"\[(P\d+-B\d+)\]\s*(.*)", line)
            if not m_block:
                continue
            tid, text = m_block.group(1), m_block.group(2)
            page_num = int(re.search(r"P(\d+)", tid).group(1))
            for pat, exp, sev in rules:
                m = re.search(pat, text, re.I)
                if m:
                    comments.append(ReviewComment(
                        target_id=tid,
                        page=page_num,
                        quote=m.group(0),
                        reviewer_name=self.reviewer_name,
                        category=self.category,
                        severity=sev,  # type: ignore
                        comment=exp,
                    ))
        return comments


class BookEditorialStyleReviewer(BaseAgyReviewer):
    """
    Agente Editorial 4 (Capítulo de Libro): Estilo Editorial, Citación y Formalismo.
    """
    reviewer_name = "Revisor de Estilo Editorial y Citación"
    category: ReviewCategory = "formalismo_tecnico"
    system_prompt = (
        "Eres un editor de estilo para publicaciones y capítulos de libro académicos. Verifica que:\n"
        "1. El registro sea formal, claro, impersonal y consistente a lo largo del capítulo.\n"
        "2. Las siglas y acrónimos se definan en su primera aparición.\n"
        "3. Toda figura, tabla o cuadro esté numerado y referenciado explícitamente en el texto.\n"
        "4. Las unidades, notaciones y formato de citas en texto sean consistentes.\n"
        "Devuelve tus hallazgos usando el esquema JSON con category=\"formalismo_tecnico\"."
    )

    def _local_heuristic_evaluate(self, section_text: str, context_text: Optional[str] = None) -> List[ReviewComment]:
        comments: List[ReviewComment] = []
        for line in section_text.splitlines():
            m_block = re.match(r"\[(P\d+-B\d+)\]\s*(.*)", line)
            if not m_block:
                continue
            tid, text = m_block.group(1), m_block.group(2)
            page_num = int(re.search(r"P(\d+)", tid).group(1))

            if re.search(r"\b(?:en|la|esta)\s+figura\b", text, re.I) and not re.search(r"\bfigura\s+\d+", text, re.I):
                comments.append(ReviewComment(
                    target_id=tid,
                    page=page_num,
                    quote="figura",
                    reviewer_name=self.reviewer_name,
                    category=self.category,
                    severity="observacion",
                    comment="Referencia ambigua a ilustración. Toda figura debe numerarse y citarse explícitamente (ej. 'Figura 1' o 'Figura 3.2').",
                ))
        return comments


class ProfileContentReviewer(BaseAgyReviewer):
    """
    Revisor universal guiado por un perfil externo cargado desde .docx, .md o .txt.
    Permite revisar cualquier tipo de documento académico (estadía, tesis, artículo, capítulo, etc.)
    siguiendo las instrucciones exactas del archivo de perfil.
    """

    reviewer_name = "Revisor de Contenido (Perfil)"
    category: ReviewCategory = "rigor_metodologico"

    def __init__(
        self,
        profile_prompt: str,
        reviewer_name: str = "Revisor de Contenido",
        agy_client: Optional[AgyClient] = None,
    ):
        super().__init__(agy_client=agy_client)
        self.reviewer_name = reviewer_name
        self.system_prompt = (
            f"{profile_prompt.strip()}\n\n"
            "Evalúa cuidadosamente la sección proporcionada siguiendo el perfil anterior.\n"
            "Para cada hallazgo relevante, asigna la categoría más adecuada en 'category' "
            "entre: \"coherencia_objetivos\", \"rigor_metodologico\", \"validacion_resultados\" o \"formalismo_tecnico\"."
        )


def mock_agent_review(
    methodology_section: Section,
    objectives_context: Section,
    agy_client: Optional[AgyClient] = None
) -> List[ReviewComment]:
    """
    Función de evaluación de la sección 'Metodología' utilizando el contexto de 'Objetivos',
    utilizando `agy` si está disponible.
    """
    agent = MethodologyReviewer(agy_client=agy_client)
    return agent.evaluate(
        section_text=methodology_section.full_text,
        context_text=objectives_context.full_text
    )


# ============================================================================
# MÓDULO 4: INYECTOR DE ANOTACIONES EN PDF (PdfAnnotator)
# ============================================================================

class PdfAnnotator:
    """
    Inyecta anotaciones visuales y notas emergentes sobre el PDF original
    mediante PyMuPDF, aplicando la paleta de colores normalizada y algoritmo
    de resaltado con doble fallback de coordenadas.
    """

    COLOR_PALETTE: Dict[ReviewCategory, Tuple[float, float, float]] = {
        "rigor_metodologico": (1.0, 0.2, 0.2),      # Rojo
        "coherencia_objetivos": (1.0, 0.5, 0.0),    # Naranja
        "validacion_resultados": (0.8, 0.2, 0.8),   # Magenta
        "formalismo_tecnico": (1.0, 0.85, 0.0),     # Amarillo
    }

    def __init__(self, metadata_index: Dict[str, Dict[str, Any]], comment_author: str = "Quirón", subject_prefix: str = "Metodología"):
        self.metadata_index = metadata_index
        self.comment_author = (comment_author or "").strip()
        self.subject_prefix = subject_prefix

    def annotate(
        self,
        input_pdf_path: str | Path,
        comments: List[ReviewComment],
        output_pdf_path: str | Path = "tesis_revisada_con_comentarios.pdf"
    ) -> Path:
        """
        Aplica resaltados y notas emergentes al PDF y exporta con compresión limpia.
        """
        if fitz is None:
            raise ImportError("PyMuPDF (fitz) es necesario para realizar la inyección de anotaciones.")

        src_path = Path(input_pdf_path)
        dest_path = Path(output_pdf_path)

        if not src_path.exists():
            raise FileNotFoundError(f"Archivo PDF original no encontrado: {src_path}")

        doc = fitz.open(src_path)
        applied_count = 0

        try:
            for comment in comments:
                page_idx = comment.page - 1  # Base 0
                if page_idx < 0 or page_idx >= len(doc):
                    logger.warning("Página %d fuera de rango para el bloque %s", comment.page, comment.target_id)
                    continue

                page = doc[page_idx]
                color = self.COLOR_PALETTE.get(comment.category, (1.0, 1.0, 0.0))
                annot = None

                # Paso 1: Búsqueda exacta de la frase (quote) en el texto renderizado
                quads = page.search_for(comment.quote)
                if quads:
                    annot = page.add_highlight_annot(quads)

                # Paso 2 (Fallback 1): Si falla la búsqueda de texto, usar el bbox del bloque indexado
                if annot is None and comment.target_id in self.metadata_index:
                    block_info = self.metadata_index[comment.target_id]
                    raw_bbox = block_info.get("bbox")
                    if raw_bbox:
                        rect = fitz.Rect(raw_bbox)
                        annot = page.add_highlight_annot(rect)
                        logger.info("Fallback por bbox aplicado para %s", comment.target_id)

                # Paso 3 (Fallback 2): Si no hay bbox, insertar nota adhesiva en el margen (72, 72 pt)
                if annot is None:
                    point = fitz.Point(72.0, 72.0)
                    annot = page.add_text_annot(point, comment.quote)
                    logger.warning("Fallback por nota adhesiva marginal aplicado para %s", comment.target_id)

                # Configurar color, metadatos y contenido emergente
                if annot is not None:
                    annot.set_colors(stroke=color)
                    contenido_anotacion = (
                        f"Ubicación: {comment.location_label}\n"
                        f"Revisor: {comment.reviewer_name}\n"
                        f"Severidad: {comment.severity.capitalize()}\n"
                        f"Categoría: {comment.category.replace('_', ' ').capitalize()}\n\n"
                        f"Observación:\n{comment.comment}"
                    )
                    annot.set_info(
                        title=self.comment_author,
                        subject=f"{self.subject_prefix}: {comment.reviewer_name}",
                        content=contenido_anotacion
                    )
                    annot.update()
                    applied_count += 1

            # Exportar con recolección de basura y deflación para compresión óptima
            doc.save(str(dest_path), garbage=4, deflate=True)
            logger.info("PDF anotado exportado en '%s' con %d anotaciones.", dest_path, applied_count)

        finally:
            doc.close()

        return dest_path


class DocxStructuredExtractor:
    """
    Extrae bloques de texto estructurados desde un documento Word (.docx),
    detectando estilos de encabezado (Heading 1/2/3, Título 1/2/3), tamaño de fuente y negritas.
    """

    def extract(
        self, docx_path: str | Path
    ) -> Tuple[str, Dict[str, Dict[str, Any]], List[TextBlockMetadata]]:
        from docx import Document
        from docx_utils import split_docx_into_pages

        src_file = Path(docx_path)
        if not src_file.exists():
            raise FileNotFoundError(f"Archivo DOCX no encontrado: {src_file}")

        doc = Document(str(src_file))
        _, page_paragraphs_map, _, all_paragraphs = split_docx_into_pages(doc)

        labeled_lines: List[str] = []
        metadata_index: Dict[str, Dict[str, Any]] = {}
        all_blocks: List[TextBlockMetadata] = []

        total_pages = max(page_paragraphs_map.keys()) + 1 if page_paragraphs_map else 0
        for page_idx in range(total_pages):
            page_num = page_idx + 1
            p_indices = page_paragraphs_map.get(page_idx, [])
            block_idx = 0

            for para_idx in p_indices:
                p = all_paragraphs[para_idx]
                clean_text = re.sub(r"\s+", " ", p.text.strip())
                if not clean_text:
                    continue

                style_name = (p.style.name or "").lower() if p.style else ""
                is_style_heading = any(
                    k in style_name for k in ("heading", "título", "titulo", "title")
                )

                font_sizes: List[float] = []
                bold_runs = 0
                total_runs = 0
                for r in p.runs:
                    if not r.text.strip():
                        continue
                    total_runs += 1
                    if r.bold:
                        bold_runs += 1
                    if r.font and r.font.size:
                        font_sizes.append(float(r.font.size.pt))

                avg_size = sum(font_sizes) / len(font_sizes) if font_sizes else 11.0
                max_size = max(font_sizes) if font_sizes else 11.0
                is_predominantly_bold = (bold_runs / total_runs >= 0.4) if total_runs else False

                if is_style_heading:
                    max_size = max(max_size, 16.0)
                    avg_size = max(avg_size, 15.0)
                    is_predominantly_bold = True

                is_heading = is_style_heading or (max_size >= 14.5) or (is_predominantly_bold and max_size >= 12.0)

                target_id = f"P{page_num}-B{block_idx}"
                block_meta = TextBlockMetadata(
                    target_id=target_id,
                    page=page_num,
                    block_idx=block_idx,
                    bbox=(0.0, float(para_idx), 0.0, float(para_idx)),
                    text=clean_text,
                    avg_font_size=round(avg_size, 2),
                    max_font_size=round(max_size, 2),
                    is_bold=is_predominantly_bold,
                    is_heading_candidate=is_heading,
                )

                all_blocks.append(block_meta)
                meta_dict = block_meta.to_dict()
                meta_dict["para_idx"] = para_idx
                metadata_index[target_id] = meta_dict
                labeled_lines.append(f"[{target_id}] {clean_text}")
                block_idx += 1

        labeled_text = "\n".join(labeled_lines)
        logger.info(
            "Extracción DOCX finalizada: %d páginas lógicas, %d párrafos procesados.",
            total_pages,
            len(all_blocks),
        )
        return labeled_text, metadata_index, all_blocks


class DocxAnnotator:
    """
    Inyecta resaltados y comentarios nativos de Word (.docx) con autor configurable
    aplicando la paleta de colores normalizada por categoría de revisión.
    """

    def __init__(self, metadata_index: Dict[str, Dict[str, Any]], comment_author: str = "Quirón"):
        self.metadata_index = metadata_index
        self.comment_author = (comment_author or "").strip()

    def annotate(
        self,
        input_docx_path: str | Path,
        comments: List[ReviewComment],
        output_docx_path: str | Path = "tesis_revisada_con_comentarios.docx",
    ) -> Path:
        from docx import Document
        from docx.enum.text import WD_COLOR_INDEX
        from docx_utils import get_all_docx_paragraphs, highlight_and_comment_in_paragraph

        color_palette = {
            "rigor_metodologico": WD_COLOR_INDEX.RED,
            "coherencia_objetivos": WD_COLOR_INDEX.DARK_YELLOW,
            "validacion_resultados": WD_COLOR_INDEX.PINK,
            "formalismo_tecnico": WD_COLOR_INDEX.YELLOW,
        }

        src_path = Path(input_docx_path)
        dest_path = Path(output_docx_path)
        if not src_path.exists():
            raise FileNotFoundError(f"Archivo DOCX original no encontrado: {src_path}")

        doc = Document(str(src_path))
        all_paragraphs = get_all_docx_paragraphs(doc)
        applied_count = 0

        for comment in comments:
            color = color_palette.get(comment.category, WD_COLOR_INDEX.YELLOW)
            contenido_anotacion = (
                f"Ubicación: {comment.location_label}\n"
                f"Revisor: {comment.reviewer_name}\n"
                f"Severidad: {comment.severity.capitalize()}\n"
                f"Categoría: {comment.category.replace('_', ' ').capitalize()}\n\n"
                f"Observación:\n{comment.comment}"
            )

            applied = False
            # Paso 1: Usar el índice exacto de párrafo del bloque referenciado
            if comment.target_id in self.metadata_index:
                para_idx = self.metadata_index[comment.target_id].get("para_idx")
                if para_idx is not None and 0 <= para_idx < len(all_paragraphs):
                    applied = highlight_and_comment_in_paragraph(
                        doc,
                        all_paragraphs[para_idx],
                        target_text=comment.quote,
                        comment_text=contenido_anotacion,
                        author=self.comment_author,
                        highlight_color=color,
                        fallback_whole_paragraph=True,
                    )

            # Paso 2 (Fallback): Buscar la cita textual en todo el documento
            if not applied and comment.quote:
                for p in all_paragraphs:
                    if comment.quote.lower() in p.text.lower():
                        applied = highlight_and_comment_in_paragraph(
                            doc,
                            p,
                            target_text=comment.quote,
                            comment_text=contenido_anotacion,
                            author=self.comment_author,
                            highlight_color=color,
                            fallback_whole_paragraph=False,
                        )
                        if applied:
                            break

            if applied:
                applied_count += 1

        doc.save(str(dest_path))
        logger.info("DOCX anotado exportado en '%s' con %d anotaciones.", dest_path, applied_count)
        return dest_path


# ============================================================================
# ORQUESTADOR DEL PIPELINE CON AGY
# ============================================================================

class ThesisReviewPipeline:
    """
    Orquestador integral del flujo de revisión:
    Extracción -> Segmentación Semántica -> Agentes antigravity-cli (`agy`) -> Anotación Visual
    Soporta PDF y Word (.docx), así como reportes de estadía/tesis y capítulos de libro.
    """

    def __init__(
        self,
        agy_command: str = "agy",
        model: str = "",
        doc_type: str = "estadia",
        comment_author: str = "Quirón",
        llm_config: Any = None,
        profile_prompt: str = "",
        profile_name: str = "",
        style_prompt: str = "",
    ):
        self.doc_type = "custom_profile" if profile_prompt.strip() else doc_type
        self.profile_prompt = profile_prompt.strip()
        self.profile_name = profile_name.strip() or "Revisor de Contenido"
        self.style_prompt = style_prompt.strip()
        self.comment_author = (comment_author or "").strip()
        self.llm_config = llm_config
        self.agy_client = AgyClient(cli_command=agy_command, model=model, llm_config=llm_config)
        self.extractor = PdfStructuredExtractor()
        self.docx_extractor = DocxStructuredExtractor()
        self.splitter = SectionSplitter(doc_type=self.doc_type)

        if self.profile_prompt:
            self.profile_agent = ProfileContentReviewer(
                profile_prompt=self.profile_prompt,
                reviewer_name=self.profile_name,
                agy_client=self.agy_client,
            )
            if self.style_prompt:
                self.profile_agent.system_prompt = f"{self.profile_agent.system_prompt}\n\n{self.style_prompt}"
        elif doc_type == "capitulo_libro":
            self.coherence_agent = BookStructureReviewer(agy_client=self.agy_client)
            self.methodology_agent = BookContentDepthReviewer(agy_client=self.agy_client)
            self.results_agent = BookConclusionsReviewer(agy_client=self.agy_client)
            self.style_agent = BookEditorialStyleReviewer(agy_client=self.agy_client)
            if self.style_prompt:
                for ag in (self.coherence_agent, self.methodology_agent, self.results_agent, self.style_agent):
                    ag.system_prompt = f"{ag.system_prompt}\n\n{self.style_prompt}"
        else:
            self.coherence_agent = CoherenceReviewer(agy_client=self.agy_client)
            self.methodology_agent = MethodologyReviewer(agy_client=self.agy_client)
            self.results_agent = ResultsReviewer(agy_client=self.agy_client)
            self.style_agent = TechnicalStyleReviewer(agy_client=self.agy_client)
            if self.style_prompt:
                for ag in (self.coherence_agent, self.methodology_agent, self.results_agent, self.style_agent):
                    ag.system_prompt = f"{ag.system_prompt}\n\n{self.style_prompt}"

    def run(
        self,
        input_pdf: str | Path,
        output_pdf: str | Path = "tesis_revisada_con_comentarios.pdf",
        skip_first_pages: int = 0
    ) -> Tuple[Path, List[ReviewComment]]:
        if self.profile_prompt:
            doc_label = f"Perfil: {self.profile_name}"
        else:
            doc_label = "Capítulo de Libro" if self.doc_type == "capitulo_libro" else "Reporte de Estadía / Tesis"
        backend_label = self.llm_config.display_name if self.llm_config is not None else "antigravity-cli ('agy')"
        logger.info(">>> Iniciando Pipeline de Auditoría (%s) con %s...", doc_label, backend_label)
        is_docx = str(input_pdf).lower().endswith(".docx")

        # 1. Extracción Estructurada de Texto
        if is_docx:
            labeled_text, metadata_index, blocks = self.docx_extractor.extract(input_pdf)
        else:
            labeled_text, metadata_index, blocks = self.extractor.extract(input_pdf)

        if skip_first_pages > 0:
            logger.info("Omitiendo las primeras %d páginas en la revisión de contenido.", skip_first_pages)
            blocks = [b for b in blocks if b.page > skip_first_pages]

        # 2. Segmentación Semántica Híbrida
        sections = self.splitter.split(blocks)
        logger.info(
            "Secciones detectadas: %d | Bloques de texto: %d",
            len(sections), len(blocks)
        )

        all_comments: List[ReviewComment] = []

        if self.profile_prompt:
            non_ref_sections = [s for s in sections if s.canonical_name != "Referencias"]
            if not non_ref_sections:
                non_ref_sections = sections

            intro_sections = [s for s in non_ref_sections if s.canonical_name == "Introducción/Enfoque"]
            ctx_intro = "\n".join(s.full_text for s in (intro_sections or non_ref_sections[:1]))

            logger.info(">>> Ejecutando revisión de contenido con perfil '%s' sobre %d sección(es)...", self.profile_name, len(non_ref_sections))
            for idx_s, sec in enumerate(non_ref_sections):
                logger.info("Auditando sección %d/%d: %s", idx_s + 1, len(non_ref_sections), sec.heading_title)
                ctx = ctx_intro if idx_s > 0 else None
                all_comments.extend(self.profile_agent.evaluate(sec.context_text if idx_s > 0 else sec.full_text, context_text=ctx))
        elif self.doc_type == "capitulo_libro":
            non_ref_sections = [s for s in sections if s.canonical_name != "Referencias"]
            intro_sections = [s for s in non_ref_sections if s.canonical_name == "Introducción/Enfoque"]
            dev_sections = [s for s in non_ref_sections if s.canonical_name == "Desarrollo/Argumentación"]
            close_sections = [s for s in non_ref_sections if s.canonical_name == "Cierre/Conclusiones"]

            # Garantizar cobertura incluso si el capítulo no tiene encabezados explícitos
            if not intro_sections and non_ref_sections:
                intro_sections = [non_ref_sections[0]]
            if not dev_sections and non_ref_sections:
                dev_sections = non_ref_sections
            if not close_sections and non_ref_sections:
                close_sections = [non_ref_sections[-1]]

            ctx_intro = "\n".join(s.full_text for s in intro_sections)
            ctx_dev_summary = "\n".join(
                f"[{s.heading_title}]\n" + "\n".join(f"[{b.target_id}] {b.text}" for b in s.blocks[:8])
                for s in dev_sections
            )
            ctx_acumulado = f"{ctx_intro}\n{ctx_dev_summary}"

            logger.info(">>> Ejecutando Revisor 1 (Estructura y Coherencia del Capítulo)...")
            for sec in intro_sections:
                logger.info("Auditoría de Estructura sobre: %s", sec.heading_title)
                all_comments.extend(self.coherence_agent.evaluate(sec.full_text))

            logger.info(">>> Ejecutando Revisor 2 (Rigor y Profundidad Teórica)...")
            for sec in dev_sections:
                logger.info("Auditoría de Profundidad sobre: %s", sec.heading_title)
                all_comments.extend(self.methodology_agent.evaluate(sec.context_text, context_text=ctx_intro))

            logger.info(">>> Ejecutando Revisor 3 (Síntesis y Conclusiones)...")
            for sec in close_sections:
                logger.info("Auditoría de Conclusiones sobre: %s", sec.heading_title)
                all_comments.extend(self.results_agent.evaluate(sec.context_text, context_text=ctx_acumulado))

            logger.info(">>> Ejecutando Revisor 4 (Estilo Editorial y Citación)...")
            for sec in non_ref_sections:
                logger.info("Auditoría Editorial sobre: %s", sec.heading_title)
                all_comments.extend(self.style_agent.evaluate(sec.full_text))
        else:
            # Identificar secciones clave para paso contextual
            obj_sections = [s for s in sections if s.canonical_name == "Planteamiento/Objetivos"]
            meth_sections = [s for s in sections if s.canonical_name == "Metodología"]
            res_sections = [s for s in sections if s.canonical_name == "Resultados/Discusión"]

            # Resumen de contexto de objetivos para los agentes posteriores
            ctx_objs = "\n".join(s.full_text for s in obj_sections)
            # Resumen de metodología para el agente de resultados
            ctx_meth_summary = "\n".join(
                f"[{s.heading_title}]\n" + "\n".join(f"[{b.target_id}] {b.text}" for b in s.blocks[:8])
                for s in meth_sections
            )
            ctx_acumulado = f"{ctx_objs}\n{ctx_meth_summary}"

            # 3. Auditoría por Agentes con antigravity-cli
            # Agente 1: Coherencia y Objetivos (Capítulos de Planteamiento/Objetivos e Introducción)
            logger.info(">>> Ejecutando Agente 1 (Coherencia y Objetivos) en capítulos pertinentes...")
            for sec in obj_sections:
                logger.info("Auditoría de Objetivos sobre: %s", sec.heading_title)
                all_comments.extend(self.coherence_agent.evaluate(sec.full_text))

            # Agente 2: Rigor Metodológico y Diseño (Capítulos técnicos, desarrollo, modelos, simulación)
            logger.info(">>> Ejecutando Agente 2 (Rigor Metodológico y Diseño) en capítulos técnicos...")
            for sec in meth_sections:
                logger.info("Auditoría Metodológica sobre: %s", sec.heading_title)
                all_comments.extend(self.methodology_agent.evaluate(sec.context_text, context_text=ctx_objs))

            # Agente 3: Validación de Resultados y Conclusiones
            logger.info(">>> Ejecutando Agente 3 (Validación de Resultados) en capítulos de pruebas y conclusiones...")
            for sec in res_sections:
                logger.info("Auditoría de Resultados sobre: %s", sec.heading_title)
                all_comments.extend(self.results_agent.evaluate(sec.context_text, context_text=ctx_acumulado))

            # Agente 4: Formalismo Técnico y Estilo (sobre todos los capítulos)
            logger.info(">>> Ejecutando Agente 4 (Formalismo Técnico y Estilo) en todos los capítulos...")
            for sec in sections:
                logger.info("Auditoría de Estilo sobre: %s", sec.heading_title)
                all_comments.extend(self.style_agent.evaluate(sec.full_text))

        logger.info("Auditoría finalizada. Total de observaciones detectadas: %d", len(all_comments))
        for idx, h in enumerate(all_comments, 1):
            logger.info("  [%02d] %s | %s (%s): %s", idx, h.location_label, h.reviewer_name, h.severity.upper(), h.comment[:80] + "..." if len(h.comment) > 80 else h.comment)

        # 4. Inyección Visual de Anotaciones en el PDF o DOCX
        if self.profile_prompt:
            subject_prefix = self.profile_name
        else:
            subject_prefix = "Revisión Editorial" if self.doc_type == "capitulo_libro" else "Metodología"
        if is_docx:
            annotator = DocxAnnotator(metadata_index=metadata_index, comment_author=self.comment_author)
        else:
            annotator = PdfAnnotator(metadata_index=metadata_index, comment_author=self.comment_author, subject_prefix=subject_prefix)
        final_pdf_path = annotator.annotate(input_pdf, all_comments, output_pdf)

        logger.info(">>> Flujo completado exitosamente.")
        return final_pdf_path, all_comments


# ============================================================================
# GENERADOR DE PDF SINTÉTICO (Para Validación y Demostración)
# ============================================================================

def create_synthetic_thesis_pdf(output_path: str | Path) -> Path:
    """
    Genera un documento PDF académico con secciones típicas y fallas
    deliberadas para validar el comportamiento del pipeline completo.
    """
    if fitz is None:
        raise ImportError("PyMuPDF no está disponible.")

    doc = fitz.open()

    # Página 1: Capítulo 1 - Planteamiento y Objetivos
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((50, 60), "Capítulo 1: Planteamiento y Objetivos", fontsize=18, fontname="helv", color=(0, 0, 0))
    p1.insert_text((50, 100), "1.1 Planteamiento del Problema", fontsize=14, fontname="helv")
    p1.insert_text((50, 130), "La latencia en redes industriales inalámbricas compromete la seguridad operacional.", fontsize=11, fontname="helv")
    p1.insert_text((50, 170), "1.2 Objetivo General", fontsize=14, fontname="helv")
    p1.insert_text((50, 200), "El objetivo es mejorar la eficiencia de la red en entornos de manufactura.", fontsize=11, fontname="helv")
    p1.insert_text((50, 240), "1.3 Objetivos Específicos", fontsize=14, fontname="helv")
    p1.insert_text((50, 270), "Primero, estudiar los protocolos existentes y comprender las causas de retardo.", fontsize=11, fontname="helv")

    # Página 2: Capítulo 2 - Metodología y Diseño Experimental
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((50, 60), "Capítulo 2: Metodología y Diseño Experimental", fontsize=18, fontname="helv")
    p2.insert_text((50, 100), "2.1 Selección de Instrumentación", fontsize=14, fontname="helv")
    p2.insert_text((50, 130), "Se implementó un nodo embebido con sensores sin especificar y una tasa de muestreo adecuada.", fontsize=11, fontname="helv")
    p2.insert_text((50, 170), "2.2 Arquitectura de Software", fontsize=14, fontname="helv")
    p2.insert_text((50, 200), "Para el procesamiento, se utilizó python por comodidad en las pruebas de laboratorio.", fontsize=11, fontname="helv")
    p2.insert_text((50, 240), "2.3 Parámetros de Transmisión", fontsize=14, fontname="helv")
    p2.insert_text((50, 270), "El tiempo de muestreo fue registrado cada 5ms a una frecuencia de 16MHz.", fontsize=11, fontname="helv")

    # Página 3: Capítulo 3 - Resultados y Discusión
    p3 = doc.new_page(width=595, height=842)
    p3.insert_text((50, 60), "Capítulo 3: Resultados y Discusión", fontsize=18, fontname="helv")
    p3.insert_text((50, 100), "3.1 Análisis de Pruebas", fontsize=14, fontname="helv")
    p3.insert_text((50, 130), "Durante las evaluaciones piloto, los resultados fueron excelentes en todas las condiciones.", fontsize=11, fontname="helv")
    p3.insert_text((50, 170), "3.2 Comparativa con el Estado del Arte", fontsize=14, fontname="helv")
    p3.insert_text((50, 200), "La topología propuesta supera a los métodos existentes sin requerir repetidores.", fontsize=11, fontname="helv")
    p3.insert_text((50, 240), "3.3 Validación de Dispersión", fontsize=14, fontname="helv")
    p3.insert_text((50, 270), "Como se aprecia en la figura, la tasa de error de paquete se redujo notablemente.", fontsize=11, fontname="helv")

    out_p = Path(output_path)
    doc.save(str(out_p))
    doc.close()
    return out_p


# ============================================================================
# BLOQUE PRINCIPAL DE EJECUCIÓN (Demo de Extremo a Extremo)
# ============================================================================

if __name__ == "__main__":
    print("=" * 80)
    print(" AUDITORÍA AUTOMATIZADA DE TESIS EN PDF CON ANTIGRAVITY-CLI (`agy`)")
    print("=" * 80)

    pdf_entrada = Path("tesis_demo.pdf")
    pdf_salida = Path("tesis_revisada_con_comentarios.pdf")

    # Comprobación de agy en la PC
    agy_instalado = bool(shutil.which("agy"))
    print(f"[*] antigravity-cli ('agy') detectado en PATH: {'SÍ' if agy_instalado else 'NO (usando fallback heurístico)'}")
    print(f"[*] PyMuPDF (fitz) detectado en Python       : {'SÍ' if fitz is not None else 'NO'}\n")

    try:
        if fitz is not None:
            # 1. Crear documento sintético de muestra
            create_synthetic_thesis_pdf(pdf_entrada)

            # 2. Instanciar y ejecutar pipeline configurado con `agy`
            pipeline = ThesisReviewPipeline(agy_command="agy")
            resultado_pdf, hallazgos = pipeline.run(pdf_entrada, pdf_salida)

            # 3. Mostrar resumen en consola
            print(f"\n[ÉXITO] Pipeline completado.")
            print(f"[PDF Generado] : {resultado_pdf.resolve()}")
            print(f"[Total Hallazgos]: {len(hallazgos)}\n")
            print("-" * 80)
            print("REPORTE DE OBSERVACIONES REGISTRADAS EN EL PDF:")
            print("-" * 80)
            for idx, h in enumerate(hallazgos, 1):
                print(f"{idx:02d}. [{h.reviewer_name}] | {h.location_label} | {h.severity.upper()}")
                print(f"    Categoría : {h.category}")
                print(f"    Cita      : \"{h.quote}\"")
                print(f"    Comentario: {h.comment}\n")
        else:
            print("[AVISO] Para ejecutar la demostración completa con generación y anotación de PDF,")
            print("        asegúrate de tener instalado: pip install pymupdf")

    except Exception as err:
        logger.error("Falla en la ejecución del pipeline: %s", err, exc_info=True)