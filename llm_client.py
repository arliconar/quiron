"""
Cliente LLM unificado para Quirón.
Soporta tres modos de ejecución bajo una misma interfaz:
  - 'cli'    : Antigravity (`agy`), GitHub CLI (`gh`), Claude Code (`claude`)
  - 'api'    : API Directa (Gemini, ChatGPT, Claude, Grok)
  - 'ollama' : Modelos locales vía Ollama (100% privado / offline)
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any, List, Optional

import requests


class GeminiRateLimiter:
    """
    Controlador de tasa de peticiones concurrente (Thread-safe Rate Limiter)
    para la API de Gemini (Free Tier / Quota limit).
    """

    def __init__(self, requests_per_minute: float = 10.0):
        self.interval = 60.0 / max(1.0, requests_per_minute)
        self.lock = threading.Lock()
        self.last_call_time = 0.0

    def wait(self):
        with self.lock:
            now = time.time()
            elapsed = now - self.last_call_time
            if elapsed < self.interval:
                time.sleep(self.interval - elapsed)
            self.last_call_time = time.time()


gemini_rate_limiter = GeminiRateLimiter(requests_per_minute=10.0)


@dataclass
class LLMConfig:
    mode: str = "cli"  # 'cli' | 'api' | 'ollama'
    # CLI
    agent_name: str = "Antigravity"
    cli_model: str = ""
    # API
    api_llm: str = ""
    api_model: str = ""
    # Ollama
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1"
    # General
    timeout_seconds: int = 180

    @property
    def display_name(self) -> str:
        if self.mode == "api":
            return f"{self.api_llm} ({self.api_model})"
        if self.mode == "ollama":
            return f"Ollama ({self.ollama_model})"
        return f"{self.agent_name} ({self.cli_model})" if self.cli_model else self.agent_name


def extract_json_payload(raw_text: str) -> Any:
    """Extrae de manera robusta un objeto o arreglo JSON desde la salida de un LLM."""
    if not raw_text:
        return None
    ansi_escape = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
    cleaned = ansi_escape.sub("", raw_text).strip()

    # 1. Bloque markdown ```json ... ```
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned)
    if m:
        try:
            return json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            pass

    # 2. Arreglo JSON [...]
    m = re.search(r"\[[\s\S]*\]", cleaned)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass

    # 3. Objeto JSON {...}
    m = re.search(r"\{[\s\S]*\}", cleaned)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return None


def list_ollama_models(ollama_url: str = "http://localhost:11434", timeout: float = 3.0) -> List[str]:
    """Consulta los modelos instalados en una instancia local de Ollama."""
    base = (ollama_url or "http://localhost:11434").rstrip("/")
    try:
        resp = requests.get(f"{base}/api/tags", timeout=timeout)
        if resp.status_code == 200:
            data = resp.json()
            models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
            return sorted(models)
    except Exception:
        pass
    return []


class LLMClient:
    """
    Cliente agnóstico de proveedor para enviar prompts de texto o JSON
    a través de CLI local, API directa u Ollama local.
    """

    def __init__(self, config: LLMConfig):
        self.config = config

    def is_available(self) -> bool:
        if self.config.mode == "cli":
            cmd_bin = {
                "GitHub CLI": "gh",
                "Claude Code": "claude",
            }.get(self.config.agent_name, "agy")
            return bool(shutil.which(cmd_bin))
        if self.config.mode == "ollama":
            return bool(self.config.ollama_model.strip())
        if self.config.mode == "api":
            return bool(self.config.api_llm and self.config.api_model)
        return False

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        temperature: float = 0.2,
        context_label: str = "",
    ) -> str:
        """Envía un prompt y devuelve la respuesta en texto plano."""
        if self.config.mode == "api":
            return self._generate_api(prompt, system_prompt=system_prompt, temperature=temperature)
        if self.config.mode == "ollama":
            return self._generate_ollama(prompt, system_prompt=system_prompt, temperature=temperature)
        return self._generate_cli(prompt, system_prompt=system_prompt, context_label=context_label)

    def generate_json(
        self,
        prompt: str,
        system_prompt: str = "",
        temperature: float = 0.15,
        context_label: str = "",
    ) -> Any:
        """Envía un prompt esperando JSON y devuelve el objeto/lista deserializado (o None)."""
        raw = self.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            context_label=context_label,
        )
        return extract_json_payload(raw)

    # ------------------------------------------------------------------
    # Modo 1: CLI Local (agy / gh / claude)
    # ------------------------------------------------------------------
    def _generate_cli(self, prompt: str, system_prompt: str = "", context_label: str = "") -> str:
        full_text = f"{system_prompt.strip()}\n\n{prompt.strip()}".strip() if system_prompt else prompt.strip()
        agent = self.config.agent_name
        model = self.config.cli_model
        temp_file: Optional[str] = None

        try:
            prompt_arg = full_text
            if len(full_text) > 2000:
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, suffix=".txt") as tf:
                    tf.write(full_text)
                    temp_file = tf.name
                prompt_arg = (
                    f"Lee atentamente el archivo completo en: {temp_file}\n"
                    "Sigue todas las instrucciones indicadas en dicho archivo y devuelve únicamente tu respuesta final."
                )

            if agent == "GitHub CLI":
                cmd = ["gh", "copilot", "explain", prompt_arg]
            elif agent == "Claude Code":
                cmd = ["claude", "-p", prompt_arg]
            else:
                cmd = ["agy", "--dangerously-skip-permissions"]
                if model:
                    cmd.extend(["--model", model])
                cmd.extend(["-p", prompt_arg])

            max_retries = 5
            base_delay = 3
            for attempt in range(max_retries):
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    timeout=self.config.timeout_seconds,
                )
                out = result.stdout.strip()
                if out:
                    ansi_escape = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
                    return ansi_escape.sub("", out).strip()

                err_msg = result.stderr.strip()
                if model and "invalid model selection" in err_msg.lower() and agent not in ("GitHub CLI", "Claude Code"):
                    lbl = f" [{context_label}]" if context_label else ""
                    print(
                        f"  [AVISO{lbl}] Modelo CLI '{model}' no reconocido por agy. Reintentando con modelo predeterminado...",
                        file=sys.stderr,
                    )
                    model = ""
                    self.config.cli_model = ""
                    cmd = ["agy", "--dangerously-skip-permissions", "-p", prompt_arg]
                    continue

                if any(k in err_msg.lower() for k in ("429", "quota", "rate", "resource")):
                    delay = base_delay * (2 ** attempt) + random.uniform(1, 4)
                    lbl = f" [{context_label}]" if context_label else ""
                    print(
                        f"  [AVISO{lbl}] Límite de peticiones (429/Cuota) en {agent}. Reintentando en {delay:.1f}s...",
                        file=sys.stderr,
                    )
                    time.sleep(delay)
                    continue

                if err_msg:
                    lbl = f" [{context_label}]" if context_label else ""
                    print(f"  [ERROR{lbl}] Fallo en {agent}: {err_msg}", file=sys.stderr)
                return ""
            return ""
        except subprocess.TimeoutExpired:
            print(f"  [ERROR] Tiempo de espera agotado en {agent} ({self.config.timeout_seconds}s).", file=sys.stderr)
            return ""
        except Exception as e:
            print(f"  [ERROR] Error al invocar {agent}: {e}", file=sys.stderr)
            return ""
        finally:
            if temp_file and os.path.exists(temp_file):
                try:
                    os.remove(temp_file)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Modo 2: API Directa (ChatGPT / Gemini / Claude / Grok)
    # ------------------------------------------------------------------
    def _generate_api(self, prompt: str, system_prompt: str = "", temperature: float = 0.2) -> str:
        api_llm = self.config.api_llm
        api_model = self.config.api_model
        combined_user = f"{system_prompt.strip()}\n\n{prompt.strip()}".strip() if system_prompt else prompt.strip()

        url = ""
        headers = {}
        payload: dict = {}

        try:
            if api_llm == "ChatGPT":
                api_key = os.environ.get("OPENAI_API_KEY", "")
                url = "https://api.openai.com/v1/chat/completions"
                headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
                messages = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": prompt})
                payload = {"model": api_model, "messages": messages, "temperature": temperature}
            elif api_llm == "Gemini":
                api_key = os.environ.get("GEMINI_API_KEY", "")
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{api_model}:generateContent?key={api_key}"
                headers = {"Content-Type": "application/json"}
                payload = {
                    "contents": [{"parts": [{"text": combined_user}]}],
                    "generationConfig": {"temperature": temperature},
                }
            elif api_llm == "Claude":
                api_key = os.environ.get("ANTHROPIC_API_KEY", "")
                url = "https://api.anthropic.com/v1/messages"
                headers = {
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                }
                payload = {
                    "model": api_model,
                    "max_tokens": 4096,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": temperature,
                }
                if system_prompt:
                    payload["system"] = system_prompt
            elif api_llm == "Grok":
                api_key = os.environ.get("XAI_API_KEY", "")
                url = "https://api.x.ai/v1/chat/completions"
                headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
                messages = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": prompt})
                payload = {"model": api_model, "messages": messages, "temperature": temperature}
            else:
                return ""

            max_retries = 10
            base_delay = 5
            for attempt in range(max_retries):
                if api_llm == "Gemini":
                    gemini_rate_limiter.wait()
                response = requests.post(url, headers=headers, json=payload, timeout=self.config.timeout_seconds)
                if response.status_code in (429, 500, 502, 503, 504):
                    retry_after = response.headers.get("Retry-After")
                    if retry_after and retry_after.isdigit():
                        delay = float(retry_after) + random.uniform(1, 3)
                    else:
                        delay = base_delay * (2 ** attempt) + random.uniform(1, 5)
                    print(
                        f"  [AVISO] HTTP {response.status_code} por {api_llm}. Reintentando en {delay:.1f}s...",
                        file=sys.stderr,
                    )
                    time.sleep(delay)
                    continue
                response.raise_for_status()
                break
            else:
                response.raise_for_status()

            data = response.json()
            if api_llm in ("ChatGPT", "Grok"):
                return data["choices"][0]["message"]["content"].strip()
            if api_llm == "Gemini":
                return data["candidates"][0]["content"]["parts"][0]["text"].strip()
            if api_llm == "Claude":
                return data["content"][0]["text"].strip()
        except Exception as e:
            print(f"  [ERROR] Fallo al invocar {api_llm} vía API: {e}", file=sys.stderr)
        return ""

    # ------------------------------------------------------------------
    # Modo 3: Ollama Local (100% privado / sin salir de la PC)
    # ------------------------------------------------------------------
    def _generate_ollama(self, prompt: str, system_prompt: str = "", temperature: float = 0.2) -> str:
        base = (self.config.ollama_url or "http://localhost:11434").rstrip("/")
        model = self.config.ollama_model.strip()
        if not model:
            print("  [ERROR] No se especificó un modelo de Ollama.", file=sys.stderr)
            return ""

        url = f"{base}/api/chat"
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature},
        }

        try:
            response = requests.post(url, json=payload, timeout=max(self.config.timeout_seconds, 300))
            response.raise_for_status()
            data = response.json()
            msg = data.get("message", {})
            return str(msg.get("content", "")).strip()
        except requests.exceptions.ConnectionError:
            print(
                f"  [ERROR] No se pudo conectar con Ollama en {base}. Verifica que Ollama esté ejecutándose.",
                file=sys.stderr,
            )
        except Exception as e:
            print(f"  [ERROR] Fallo al invocar Ollama ({model}): {e}", file=sys.stderr)
        return ""
