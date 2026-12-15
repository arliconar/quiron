"""
Orquestador dinámico multi-agente basado en la guía editorial/rúbrica.
Arquitectura en 3 etapas (compatible con CLI, API Directa y Ollama):
  1. Planificador  : Analiza la guía y define agentes especializados por dimensión/sección.
  2. Especialistas : Ejecuta cada agente en paralelo sobre sus criterios asignados.
  3. Consolidador  : Ensambla el dictamen final respetando orden, escalas y formato de la guía.
"""

from __future__ import annotations

import concurrent.futures
import sys
from dataclasses import dataclass
from typing import List, Optional, Tuple

from llm_client import LLMClient


@dataclass
class PlannedAgent:
    agent_name: str
    role: str
    guide_items: str
    focus_sections: str = "Todo el documento"


PLANNER_SYSTEM_PROMPT = (
    "Eres un arquitecto de evaluación editorial y académica. "
    "Tu tarea es analizar una GUÍA / RÚBRICA DE EVALUACIÓN y dividirla en entre 2 y {max_agents} "
    "agentes evaluadores especializados (si la guía es muy corta y tiene menos de 3 preguntas, devuelve solo 1 agente).\n\n"
    "REGLAS ESTRICTAS:\n"
    "1. TODAS las preguntas, criterios, escalas o incisos de la guía deben quedar cubiertos sin omitir ninguno.\n"
    "2. Agrupa criterios afines bajo un mismo agente (ej. Originalidad y Contribución, Rigor Metodológico, "
    "Estructura y Redacción, Referencias y Formato, Conclusiones/Dictamen).\n"
    "3. En 'guide_items', copia textualmente las preguntas, escalas y formatos de respuesta asignados a ese agente.\n"
    "4. Devuelve ÚNICAMENTE un arreglo JSON válido con esta estructura exacta (sin markdown ni texto extra):\n"
    "[\n"
    "  {{\n"
    "    \"agent_name\": \"Nombre corto del agente especialista\",\n"
    "    \"role\": \"Instrucción de rol experto para evaluar estos criterios\",\n"
    "    \"guide_items\": \"Texto exacto de los reactivos/preguntas/escalas asignados\",\n"
    "    \"focus_sections\": \"Secciones del documento a priorizar\"\n"
    "  }}\n"
    "]"
)


CONSOLIDATOR_SYSTEM_PROMPT = (
    "Eres el Editor Jefe encargado de consolidar las evaluaciones parciales de varios árbitros especialistas "
    "en un único dictamen final limpio en texto plano.\n\n"
    "REGLAS ESTRICTAS:\n"
    "1. Respeta exactamente el orden, la numeración y el formato (valores, escalas o comentarios abiertos) "
    "de la GUÍA ORIGINAL.\n"
    "2. Asegúrate de que TODAS las preguntas de la guía original aparezcan contestadas exactamente una vez.\n"
    "3. Si la guía incluye una calificación global, promedio o dictamen final (ej. Aceptar / Aceptar con cambios / Rechazar), "
    "calcula o redacta ese cierre de manera 100% coherente con los hallazgos de los especialistas.\n"
    "4. Conserva la evidencia concreta (páginas, secciones, argumentos) aportada por cada especialista.\n"
    "5. Devuelve únicamente el texto plano final listo para guardarse en un archivo .txt (sin bloques markdown innecesarios)."
)


class GuideOrchestrator:
    """
    Orquesta la resolución de una guía/rúbrica editorial dividiéndola dinámicamente
    en agentes especialistas en paralelo y consolidando sus respuestas.
    """

    def __init__(self, llm_client: LLMClient, max_agents: int = 5):
        self.llm_client = llm_client
        self.max_agents = max(1, min(8, int(max_agents)))

    def plan_agents(self, guide_text: str) -> List[PlannedAgent]:
        """Etapa 1: Lee la guía y genera el plan de agentes especialistas."""
        fallback = [
            PlannedAgent(
                agent_name="Evaluador Editorial Integral",
                role="Eres un dictaminador editorial experto encargado de responder todos los criterios de la guía.",
                guide_items=guide_text.strip(),
                focus_sections="Todo el documento",
            )
        ]

        if len(guide_text.strip()) < 120:
            return fallback

        sys_prompt = PLANNER_SYSTEM_PROMPT.format(max_agents=self.max_agents)
        user_prompt = f"=== GUÍA / RÚBRICA A DIVIDIR ===\n{guide_text.strip()}"

        parsed = self.llm_client.generate_json(
            prompt=user_prompt,
            system_prompt=sys_prompt,
            temperature=0.1,
            context_label="Planificador Guía",
        )

        if not isinstance(parsed, list) or not parsed:
            print("  [AVISO] El planificador no devolvió una lista JSON válida; se usará 1 agente integral.", file=sys.stderr)
            return fallback

        planned: List[PlannedAgent] = []
        for idx, item in enumerate(parsed[: self.max_agents], 1):
            if not isinstance(item, dict):
                continue
            name = str(item.get("agent_name", "")).strip() or f"Agente Especialista {idx}"
            role = str(item.get("role", "")).strip() or f"Eres {name}, evaluador editorial especializado."
            items_txt = str(item.get("guide_items", "")).strip()
            focus = str(item.get("focus_sections", "Todo el documento")).strip() or "Todo el documento"
            if not items_txt:
                continue
            planned.append(PlannedAgent(agent_name=name, role=role, guide_items=items_txt, focus_sections=focus))

        return planned if planned else fallback

    def run_specialist(self, agent: PlannedAgent, full_text: str, base_qa_prompt: str = "") -> Tuple[PlannedAgent, str]:
        """Etapa 2: Ejecuta un agente especialista sobre su subconjunto de criterios."""
        sys_prompt = (
            f"{agent.role}\n\n"
            f"{base_qa_prompt.strip()}\n\n"
            f"IMPORTANTE: Responde ÚNICAMENTE los reactivos asignados a tu rol ({agent.agent_name}). "
            f"Prioriza las secciones: {agent.focus_sections}. "
            "Respeta estrictamente las escalas, valores o comentarios abiertos solicitados en cada reactivo "
            "y fundamenta tus respuestas en el documento real."
        ).strip()

        user_prompt = (
            f"=== REACTIVOS ASIGNADOS ({agent.agent_name}) ===\n{agent.guide_items}\n\n"
            f"=== DOCUMENTO A EVALUAR ===\n{full_text}"
        )

        response = self.llm_client.generate(
            prompt=user_prompt,
            system_prompt=sys_prompt,
            temperature=0.2,
            context_label=agent.agent_name,
        )
        return agent, response.strip()

    def consolidate(
        self,
        guide_text: str,
        agent_outputs: List[Tuple[PlannedAgent, str]],
        base_qa_prompt: str = "",
    ) -> str:
        """Etapa 3: Consolida las respuestas de todos los especialistas en el orden exacto de la guía."""
        valid_outputs = [(ag, txt) for ag, txt in agent_outputs if txt and txt.strip()]
        if not valid_outputs:
            return ""

        if len(valid_outputs) == 1:
            return valid_outputs[0][1]

        partial_blocks = []
        for ag, txt in valid_outputs:
            partial_blocks.append(f"--- RESPUESTAS DE: {ag.agent_name} ---\n{txt}")
        partials_joined = "\n\n".join(partial_blocks)

        sys_prompt = CONSOLIDATOR_SYSTEM_PROMPT
        if base_qa_prompt.strip():
            sys_prompt = f"{sys_prompt}\n\n[LINEAMIENTOS ADICIONALES]\n{base_qa_prompt.strip()}"

        user_prompt = (
            f"=== GUÍA ORIGINAL COMPLETA ===\n{guide_text.strip()}\n\n"
            f"=== EVALUACIONES PARCIALES DE LOS AGENTES ESPECIALISTAS ===\n{partials_joined}"
        )

        consolidated = self.llm_client.generate(
            prompt=user_prompt,
            system_prompt=sys_prompt,
            temperature=0.15,
            context_label="Consolidador Editorial",
        )

        if consolidated.strip():
            return consolidated.strip()

        # Fallback limpio si el consolidador no devolvió texto
        return partials_joined

    def run(
        self,
        full_text: str,
        guide_text: str,
        base_qa_prompt: str = "",
        num_workers: int = 4,
        stop_event=None,
    ) -> str:
        """Ejecuta el flujo completo Planificador -> Especialistas en paralelo -> Consolidador."""
        print(f"[Orquestador de Guía] Etapa 1/3: Analizando guía para crear agentes especializados ({self.llm_client.config.display_name})...")
        agents = self.plan_agents(guide_text)
        print(f"[Orquestador de Guía] Se crearon {len(agents)} agente(s) especialista(s):")
        for idx, ag in enumerate(agents, 1):
            print(f"  {idx}. {ag.agent_name} (enfoque: {ag.focus_sections})")

        if stop_event and stop_event.is_set():
            return ""

        print(f"[Orquestador de Guía] Etapa 2/3: Ejecutando {len(agents)} agente(s) en paralelo...")
        max_w = max(1, min(int(num_workers), len(agents)))
        ordered_results: List[Optional[Tuple[PlannedAgent, str]]] = [None] * len(agents)

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_w) as executor:
            future_map = {
                executor.submit(self.run_specialist, ag, full_text, base_qa_prompt): idx
                for idx, ag in enumerate(agents)
            }
            for future in concurrent.futures.as_completed(future_map):
                if stop_event and stop_event.is_set():
                    executor.shutdown(wait=False, cancel_futures=True)
                    return ""
                idx = future_map[future]
                ag = agents[idx]
                try:
                    res = future.result()
                    ordered_results[idx] = res
                    status = "completado" if res[1] else "sin respuesta"
                    print(f"  ✓ Agente '{ag.agent_name}' {status}.")
                except Exception as exc:
                    print(f"  ✗ Agente '{ag.agent_name}' falló: {exc}", file=sys.stderr)
                    ordered_results[idx] = (ag, "")

        if stop_event and stop_event.is_set():
            return ""

        final_pairs = [r for r in ordered_results if r is not None]
        if len(final_pairs) > 1:
            print("[Orquestador de Guía] Etapa 3/3: Consolidando respuestas en el formato exacto de la guía...")
        else:
            print("[Orquestador de Guía] Etapa 3/3: Finalizando reporte...")

        return self.consolidate(guide_text, final_pairs, base_qa_prompt=base_qa_prompt)
