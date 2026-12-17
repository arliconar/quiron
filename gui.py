import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk
import threading
import sys
import os
import queue
import json

# Importar la lógica de corrección
try:
    from corrector import corregir_reporte_pdf
except ImportError:
    messagebox.showerror("Error", "No se encontró el archivo corrector.py")
    sys.exit(1)

CONFIG_FILE = "config.json"

MODELS_JSON = {
    "Gemini": [
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
        "gemini-pro-latest"
    ],
    "ChatGPT": [
        "gpt-4o-mini",
        "gpt-4o",
        "o3-mini",
        "o1",
        "gpt-4.5-preview",
        "gpt-4-turbo",
        "gpt-3.5-turbo"
    ],
    "Claude": [
        "claude-3-7-sonnet-20250219",
        "claude-3-5-sonnet-20241022",
        "claude-3-5-haiku-20241022",
        "claude-3-opus-20240229"
    ],
    "Grok": [
        "grok-2",
        "grok-2-mini",
        "grok-beta"
    ]
}

CLI_MODELS = [
    "Gemini 4 Neon (Medium)",
    "Gemini 4 Neon (Low)",
    "Gemini 4 Neon (High)",
    "Gemini 4 Neon (XHigh)",
    "Gemini 4 Carbon (Low)",
    "Gemini 4 Carbon (Medium)",
    "Gemini 4 Carbon (High)",
    "Gemini 4 Hydrogen (Low)",
    "Gemini 4 Hydrogen (Medium)",
    "Gemini 4 Hydrogen (High)",
    "Gemini 4 Hydrogen (XHigh)",
    "Orchestrator (Neon)",
    "Orchestrator (Carbon)",
    "Orchestrator (Argon)",
    "Claude Sonnet 5.5 (Low)",
    "Claude Sonnet 5.5 (Medium)",
    "Claude Sonnet 5.5 (High)",
    "Claude Opus 5.5 (Low)",
    "Claude Opus 5.5 (Medium)",
    "Claude Opus 5.5 (High)",
]

LEGACY_CLI_MODELS = {
    "gemini-3.8-flash-low",
    "gemini-3.8-flash-medium",
    "gemini-3.8-flash-high",
    "claude-sonnet-5-5-low",
    "claude-opus-5-5-low",
    "gpt-oss-120b-medium",
}

ctk.set_appearance_mode("System")
ctk.set_default_color_theme("blue")


class StdoutRedirector:
    def __init__(self, text_widget, msg_queue):
        self.text_widget = text_widget
        self.msg_queue = msg_queue

    def write(self, string):
        self.msg_queue.put(string)

    def flush(self):
        pass


class QuironGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Quirón - Revisión de Documentos Académicos")
        self.root.geometry("780x690")
        self.root.minsize(700, 600)
        self.root.resizable(True, True)

        self.stop_event = threading.Event()

        # --- Variables de revisión (Pestaña 1) ---
        self.input_file = ctk.StringVar()
        self.guide_file = ctk.StringVar()
        self.profile_map = {}  # label -> abs path
        self.profile_label_var = ctk.StringVar(value="")
        self.profile_path_var = ctk.StringVar(value="")
        self.do_spelling_var = ctk.BooleanVar(value=True)
        self.do_methodology_var = ctk.BooleanVar(value=True)
        self.do_guide_var = ctk.BooleanVar(value=False)

        # --- Variables de configuración (Pestaña 2) ---
        self.mode_var = ctk.StringVar(value="cli")  # 'cli' | 'api' | 'ollama'
        self.agent_var = ctk.StringVar(value="Antigravity")
        self.cli_model_var = ctk.StringVar(value=CLI_MODELS[0])

        self.api_llm_var = ctk.StringVar(value="Gemini")
        self.api_model_var = ctk.StringVar(value="gemini-2.5-flash")
        self.api_key_var = ctk.StringVar()

        self.ollama_url_var = ctk.StringVar(value="http://localhost:11434")
        self.ollama_model_var = ctk.StringVar(value="llama3.1")

        self.comment_author_var = ctk.StringVar(value="Quirón")
        self.style_map = {}  # label -> abs path
        self.style_label_var = ctk.StringVar(value="Ninguno (predeterminado)")
        self.style_path_var = ctk.StringVar(value="")

        self.num_skip_pages_var = ctk.StringVar(value="0")
        self.agents_var = ctk.IntVar(value=8)
        self.overwrite_var = ctk.BooleanVar(value=False)
        self.use_guide_agents_var = ctk.BooleanVar(value=True)

        self.config_data = self.load_config()
        self.msg_queue = queue.Queue()

        self.create_widgets()
        self.apply_config()

        # Actualizar resumen cuando cambian ajustes clave
        for var in (
            self.mode_var,
            self.agent_var,
            self.cli_model_var,
            self.api_llm_var,
            self.api_model_var,
            self.ollama_model_var,
            self.comment_author_var,
            self.style_label_var,
        ):
            var.trace_add("write", lambda *_: self.update_status_summary())
        self.update_status_summary()

        self.root.after(100, self.process_queue)

        # Redirigir stdout y stderr a la consola integrada
        sys.stdout = StdoutRedirector(self.console_text, self.msg_queue)
        sys.stderr = StdoutRedirector(self.console_text, self.msg_queue)

    # ========================================================================
    # PERSISTENCIA DE CONFIGURACIÓN
    # ========================================================================

    def load_config(self):
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def save_config(self):
        self.config_data["api_keys"] = self.config_data.get("api_keys", {})
        llm = self.api_llm_var.get()
        key = self.api_key_var.get()
        if key:
            self.config_data["api_keys"][llm] = key

        self.config_data["mode"] = self.mode_var.get()
        self.config_data["last_agent"] = self.agent_var.get()
        self.config_data["cli_model"] = self.cli_model_var.get()
        self.config_data["last_llm"] = llm
        self.config_data["last_model"] = self.api_model_var.get()
        self.config_data["ollama_url"] = self.ollama_url_var.get().strip()
        self.config_data["ollama_model"] = self.ollama_model_var.get().strip()
        self.config_data["profile_path"] = self.profile_path_var.get().strip()
        self.config_data["style_path"] = self.style_path_var.get().strip()
        self.config_data["comment_author"] = self.comment_author_var.get().strip()
        self.config_data["use_custom_author"] = self.comment_author_var.get().strip() != "Quirón"
        self.config_data["use_guide_agents"] = self.use_guide_agents_var.get()
        self.config_data["overwrite"] = self.overwrite_var.get()
        self.config_data["num_agents"] = self.agents_var.get()
        self.config_data["skip_first_pages"] = self.num_skip_pages_var.get().strip() or "0"

        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self.config_data, f, indent=4)
        except Exception as e:
            print(f"Error guardando configuración: {e}", file=sys.stderr)

    def apply_config(self):
        if "mode" in self.config_data and self.config_data["mode"] in ("cli", "api", "ollama"):
            self.mode_var.set(self.config_data["mode"])
        if "last_agent" in self.config_data:
            saved_agent = self.config_data["last_agent"]
            if saved_agent not in ("Antigravity", "Claude Code"):
                saved_agent = "Antigravity"
            self.agent_var.set(saved_agent)
        if "cli_model" in self.config_data:
            saved_cli = self.config_data["cli_model"]
            if saved_cli in LEGACY_CLI_MODELS or not saved_cli:
                saved_cli = CLI_MODELS[0]
            self.cli_model_var.set(saved_cli)
        if "last_llm" in self.config_data and self.config_data["last_llm"] in MODELS_JSON:
            self.api_llm_var.set(self.config_data["last_llm"])
        if "last_model" in self.config_data and self.config_data["last_model"]:
            self.api_model_var.set(self.config_data["last_model"])
        if "ollama_url" in self.config_data and self.config_data["ollama_url"]:
            self.ollama_url_var.set(str(self.config_data["ollama_url"]))
        if "ollama_model" in self.config_data and self.config_data["ollama_model"]:
            self.ollama_model_var.set(str(self.config_data["ollama_model"]))

        if "profile_path" in self.config_data and self.config_data["profile_path"]:
            if os.path.exists(self.config_data["profile_path"]):
                self._select_profile_path(self.config_data["profile_path"])
        if "style_path" in self.config_data and self.config_data["style_path"]:
            if os.path.exists(self.config_data["style_path"]):
                self._select_style_path(self.config_data["style_path"])

        # Migración limpia del autor (soporta config anterior con use_custom_author)
        if "comment_author" in self.config_data:
            saved_author = str(self.config_data["comment_author"])
            if self.config_data.get("use_custom_author", True):
                self.comment_author_var.set(saved_author)
            else:
                self.comment_author_var.set("Quirón")
        if "use_guide_agents" in self.config_data:
            self.use_guide_agents_var.set(bool(self.config_data["use_guide_agents"]))
        if "overwrite" in self.config_data:
            self.overwrite_var.set(bool(self.config_data["overwrite"]))
        if "num_agents" in self.config_data:
            try:
                val = max(1, min(30, int(self.config_data["num_agents"])))
                self.agents_var.set(val)
                self.agents_label.configure(text=str(val))
            except Exception:
                pass
        if "skip_first_pages" in self.config_data:
            self.num_skip_pages_var.set(str(self.config_data["skip_first_pages"]))

        self.toggle_mode()

    # ========================================================================
    # CONSTRUCCIÓN DE INTERFAZ (2 PESTAÑAS: REVISAR | CONFIGURACIÓN)
    # ========================================================================

    def create_widgets(self):
        self.tabview = ctk.CTkTabview(self.root)
        self.tabview.pack(fill=tk.BOTH, expand=True, padx=16, pady=14)

        self.tab_review = self.tabview.add("Revisar")
        self.tab_config = self.tabview.add("Configuración")

        self._build_review_tab(self.tab_review)
        self._build_config_tab(self.tab_config)

    def _build_review_tab(self, parent):
        # --- Bloque 1: Archivos ---
        files_card = ctk.CTkFrame(parent)
        files_card.pack(fill=tk.X, padx=8, pady=(6, 10))
        files_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(files_card, text="Documento (PDF / DOCX):").grid(row=0, column=0, sticky=tk.W, padx=12, pady=(12, 6))
        self.file_entry = ctk.CTkEntry(files_card, textvariable=self.input_file, state="readonly", placeholder_text="Selecciona el archivo a revisar...")
        self.file_entry.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(4, 6), pady=(12, 6))
        ctk.CTkButton(files_card, text="Buscar...", command=self.browse_file, width=105).grid(row=0, column=3, padx=(0, 12), pady=(12, 6))

        ctk.CTkLabel(files_card, text="Guía / Rúbrica (opcional):").grid(row=1, column=0, sticky=tk.W, padx=12, pady=(4, 12))
        self.guide_entry = ctk.CTkEntry(files_card, textvariable=self.guide_file, state="readonly", placeholder_text="Opcional: genera *_reporte_guia.txt")
        self.guide_entry.grid(row=1, column=1, sticky="ew", padx=(4, 6), pady=(4, 12))
        ctk.CTkButton(files_card, text="✕", width=34, fg_color="gray35", hover_color="gray25", command=self.clear_guide).grid(row=1, column=2, padx=(0, 6), pady=(4, 12))
        ctk.CTkButton(files_card, text="Buscar...", command=self.browse_guide, width=105).grid(row=1, column=3, padx=(0, 12), pady=(4, 12))

        # --- Bloque 2: Perfil y Tareas ---
        profile_card = ctk.CTkFrame(parent)
        profile_card.pack(fill=tk.X, padx=8, pady=(0, 10))
        profile_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(profile_card, text="Perfil de revisión:").grid(row=0, column=0, sticky=tk.W, padx=12, pady=(12, 6))
        profile_row = ctk.CTkFrame(profile_card, fg_color="transparent")
        profile_row.grid(row=0, column=1, sticky="ew", padx=(4, 12), pady=(12, 6))
        self.profile_combo = ctk.CTkComboBox(
            profile_row,
            variable=self.profile_label_var,
            values=[],
            state="readonly",
            width=310,
            command=self.on_profile_selected,
        )
        self.profile_combo.pack(side=tk.LEFT, padx=(0, 8))
        ctk.CTkButton(profile_row, text="Cargar (.docx/.md/.txt)", width=165, fg_color="gray30", hover_color="gray20", command=self.browse_profile).pack(side=tk.LEFT)
        self._load_builtin_profiles_into_combo()

        ctk.CTkLabel(profile_card, text="Tareas a ejecutar:").grid(row=1, column=0, sticky=tk.W, padx=12, pady=(4, 12))
        tasks_row = ctk.CTkFrame(profile_card, fg_color="transparent")
        tasks_row.grid(row=1, column=1, sticky=tk.W, padx=(4, 12), pady=(4, 12))
        ctk.CTkCheckBox(tasks_row, text="Ortografía", variable=self.do_spelling_var).pack(side=tk.LEFT, padx=(0, 18))
        self.methodology_cb = ctk.CTkCheckBox(tasks_row, text="Revisión de Contenido", variable=self.do_methodology_var)
        self.methodology_cb.pack(side=tk.LEFT, padx=(0, 18))
        self.guide_cb = ctk.CTkCheckBox(tasks_row, text="Evaluación con Guía (TXT)", variable=self.do_guide_var)
        self.guide_cb.pack(side=tk.LEFT)

        # --- Bloque 3: Resumen activo + Acciones ---
        action_bar = ctk.CTkFrame(parent, fg_color="transparent")
        action_bar.pack(fill=tk.X, padx=8, pady=(0, 8))

        self.status_summary_label = ctk.CTkLabel(
            action_bar,
            text="",
            text_color="gray65",
            font=ctk.CTkFont(size=12),
            anchor="w",
        )
        self.status_summary_label.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 10))

        self.run_button = ctk.CTkButton(
            action_bar,
            text="Iniciar Revisión",
            command=self.start_correction,
            width=150,
            height=36,
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.run_button.pack(side=tk.RIGHT, padx=(6, 0))

        self.stop_button = ctk.CTkButton(
            action_bar,
            text="Detener",
            command=self.stop_correction,
            width=95,
            height=36,
            fg_color="#C62828",
            hover_color="#B71C1C",
            font=ctk.CTkFont(weight="bold"),
            state=tk.DISABLED,
        )
        self.stop_button.pack(side=tk.RIGHT, padx=(6, 0))

        # --- Bloque 4: Progreso y Consola ---
        console_card = ctk.CTkFrame(parent)
        console_card.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 6))

        console_header = ctk.CTkFrame(console_card, fg_color="transparent")
        console_header.pack(fill=tk.X, padx=12, pady=(10, 4))
        ctk.CTkLabel(console_header, text="Progreso", font=ctk.CTkFont(size=13, weight="bold")).pack(side=tk.LEFT)
        self.progress_label = ctk.CTkLabel(console_header, text="0/0 páginas (0.0%)", font=ctk.CTkFont(size=12, weight="bold"))
        self.progress_label.pack(side=tk.RIGHT)

        self.progress_bar = ctk.CTkProgressBar(console_card)
        self.progress_bar.pack(fill=tk.X, padx=12, pady=(0, 6))
        self.progress_bar.set(0)

        self.console_text = ctk.CTkTextbox(console_card, wrap=tk.WORD, state=tk.DISABLED, font=("Consolas", 12))
        self.console_text.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 12))

    def _build_config_tab(self, parent):
        scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        scroll.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        # --- Tarjeta 1: Motor IA ---
        engine_card = ctk.CTkFrame(scroll)
        engine_card.pack(fill=tk.X, padx=4, pady=(4, 10))
        ctk.CTkLabel(engine_card, text="Motor de Inteligencia Artificial", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=12, pady=(10, 6))

        mode_row = ctk.CTkFrame(engine_card, fg_color="transparent")
        mode_row.pack(fill=tk.X, padx=12, pady=(0, 8))
        ctk.CTkRadioButton(mode_row, text="CLI Local (agy, claude)", variable=self.mode_var, value="cli", command=self.toggle_mode).pack(side=tk.LEFT, padx=(0, 16))
        ctk.CTkRadioButton(mode_row, text="API Directa", variable=self.mode_var, value="api", command=self.toggle_mode).pack(side=tk.LEFT, padx=(0, 16))
        ctk.CTkRadioButton(mode_row, text="Local (Ollama)", variable=self.mode_var, value="ollama", command=self.toggle_mode).pack(side=tk.LEFT)

        self.engine_container = ctk.CTkFrame(engine_card, fg_color="transparent")
        self.engine_container.pack(fill=tk.X, padx=12, pady=(0, 10))

        # CLI Frame
        self.cli_frame = ctk.CTkFrame(self.engine_container, fg_color="transparent")
        ctk.CTkLabel(self.cli_frame, text="Agente CLI:", width=110, anchor="w").grid(row=0, column=0, sticky=tk.W, pady=4)
        self.agent_combo = ctk.CTkComboBox(self.cli_frame, variable=self.agent_var, values=["Antigravity", "Claude Code"], state="readonly", width=200)
        self.agent_combo.grid(row=0, column=1, sticky=tk.W, padx=8, pady=4)
        self.terminal_button = ctk.CTkButton(self.cli_frame, text="Terminal Antigravity", width=150, fg_color="gray30", hover_color="gray20", command=self.login_antigravity)
        self.terminal_button.grid(row=0, column=2, sticky=tk.W, padx=8, pady=4)

        ctk.CTkLabel(self.cli_frame, text="Modelo CLI:", width=110, anchor="w").grid(row=1, column=0, sticky=tk.W, pady=4)
        self.cli_model_combo = ctk.CTkComboBox(self.cli_frame, variable=self.cli_model_var, values=CLI_MODELS, state="normal", width=260)
        self.cli_model_combo.grid(row=1, column=1, columnspan=2, sticky=tk.W, padx=8, pady=4)

        # API Frame
        self.api_frame = ctk.CTkFrame(self.engine_container, fg_color="transparent")
        ctk.CTkLabel(self.api_frame, text="Proveedor:", width=110, anchor="w").grid(row=0, column=0, sticky=tk.W, pady=4)
        self.api_llm_combo = ctk.CTkComboBox(self.api_frame, variable=self.api_llm_var, values=list(MODELS_JSON.keys()), state="readonly", width=180)
        self.api_llm_combo.grid(row=0, column=1, sticky=tk.W, padx=8, pady=4)

        ctk.CTkLabel(self.api_frame, text="Modelo API:", width=110, anchor="w").grid(row=1, column=0, sticky=tk.W, pady=4)
        self.api_model_combo = ctk.CTkComboBox(self.api_frame, variable=self.api_model_var, state="normal", width=250)
        self.api_model_combo.grid(row=1, column=1, sticky=tk.W, padx=8, pady=4)

        ctk.CTkLabel(self.api_frame, text="API Key:", width=110, anchor="w").grid(row=2, column=0, sticky=tk.W, pady=4)
        self.api_key_entry = ctk.CTkEntry(self.api_frame, textvariable=self.api_key_var, show="*", width=280)
        self.api_key_entry.grid(row=2, column=1, sticky=tk.W, padx=8, pady=4)
        self.api_key_entry.bind("<FocusOut>", lambda e: self.trigger_remote_models_update())
        self.api_key_entry.bind("<Return>", lambda e: self.trigger_remote_models_update())

        self.api_llm_var.trace_add("write", self.update_api_key_from_config)
        self.update_api_key_from_config()

        # Ollama Frame
        self.ollama_frame = ctk.CTkFrame(self.engine_container, fg_color="transparent")
        ctk.CTkLabel(self.ollama_frame, text="URL Ollama:", width=110, anchor="w").grid(row=0, column=0, sticky=tk.W, pady=4)
        self.ollama_url_entry = ctk.CTkEntry(self.ollama_frame, textvariable=self.ollama_url_var, width=230)
        self.ollama_url_entry.grid(row=0, column=1, sticky=tk.W, padx=8, pady=4)
        ctk.CTkButton(self.ollama_frame, text="Detectar modelos", width=140, fg_color="gray30", hover_color="gray20", command=self.refresh_ollama_models).grid(row=0, column=2, padx=6, pady=4)

        ctk.CTkLabel(self.ollama_frame, text="Modelo Ollama:", width=110, anchor="w").grid(row=1, column=0, sticky=tk.W, pady=4)
        self.ollama_model_combo = ctk.CTkComboBox(
            self.ollama_frame,
            variable=self.ollama_model_var,
            values=["llama3.1", "qwen2.5:14b", "mistral", "gemma3"],
            state="normal",
            width=230,
        )
        self.ollama_model_combo.grid(row=1, column=1, sticky=tk.W, padx=8, pady=4)

        # --- Tarjeta 2: Identidad y Estilo ---
        identity_card = ctk.CTkFrame(scroll)
        identity_card.pack(fill=tk.X, padx=4, pady=(0, 10))
        ctk.CTkLabel(identity_card, text="Identidad y Estilo de Escritura", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=12, pady=(10, 6))

        author_row = ctk.CTkFrame(identity_card, fg_color="transparent")
        author_row.pack(fill=tk.X, padx=12, pady=4)
        ctk.CTkLabel(author_row, text="Autor en comentarios:", width=155, anchor="w").pack(side=tk.LEFT)
        self.custom_author_entry = ctk.CTkEntry(
            author_row,
            textvariable=self.comment_author_var,
            placeholder_text="Dejar vacío para no mostrar nombre",
            width=260,
        )
        self.custom_author_entry.pack(side=tk.LEFT, padx=(6, 8))
        ctk.CTkLabel(author_row, text="(vacío = sin autor)", text_color="gray60", font=ctk.CTkFont(size=12)).pack(side=tk.LEFT)

        style_row = ctk.CTkFrame(identity_card, fg_color="transparent")
        style_row.pack(fill=tk.X, padx=12, pady=(4, 12))
        ctk.CTkLabel(style_row, text="Estilo de escritura:", width=155, anchor="w").pack(side=tk.LEFT)
        self.style_combo = ctk.CTkComboBox(
            style_row,
            variable=self.style_label_var,
            values=[],
            state="readonly",
            width=220,
            command=self.on_style_selected,
        )
        self.style_combo.pack(side=tk.LEFT, padx=(6, 6))
        ctk.CTkButton(style_row, text="Crear desde ejemplos...", width=155, command=self.open_style_creator).pack(side=tk.LEFT, padx=(0, 6))
        ctk.CTkButton(style_row, text="Cargar...", width=80, fg_color="gray30", hover_color="gray20", command=self.browse_style).pack(side=tk.LEFT)
        self._load_styles_into_combo()

        # --- Tarjeta 3: Opciones Avanzadas ---
        adv_card = ctk.CTkFrame(scroll)
        adv_card.pack(fill=tk.X, padx=4, pady=(0, 8))
        ctk.CTkLabel(adv_card, text="Opciones Avanzadas", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=12, pady=(10, 6))

        row_adv1 = ctk.CTkFrame(adv_card, fg_color="transparent")
        row_adv1.pack(fill=tk.X, padx=12, pady=4)
        ctk.CTkLabel(row_adv1, text="Omitir primeras páginas:", width=155, anchor="w").pack(side=tk.LEFT)
        self.skip_entry = ctk.CTkEntry(row_adv1, textvariable=self.num_skip_pages_var, width=65)
        self.skip_entry.pack(side=tk.LEFT, padx=(6, 8))
        ctk.CTkLabel(row_adv1, text="(0 = revisar desde la página 1)", text_color="gray60", font=ctk.CTkFont(size=12)).pack(side=tk.LEFT)

        row_adv2 = ctk.CTkFrame(adv_card, fg_color="transparent")
        row_adv2.pack(fill=tk.X, padx=12, pady=4)
        ctk.CTkLabel(row_adv2, text="Hilos paralelos:", width=155, anchor="w").pack(side=tk.LEFT)
        self.agents_label = ctk.CTkLabel(row_adv2, text=f"{self.agents_var.get()}", width=28)
        self.agents_label.pack(side=tk.LEFT, padx=(6, 6))
        ctk.CTkSlider(row_adv2, from_=1, to=30, variable=self.agents_var, command=self.update_agents_label, width=220).pack(side=tk.LEFT)

        row_adv3 = ctk.CTkFrame(adv_card, fg_color="transparent")
        row_adv3.pack(fill=tk.X, padx=12, pady=(6, 6))
        ctk.CTkCheckBox(row_adv3, text="Dividir guías en agentes especializados", variable=self.use_guide_agents_var).pack(side=tk.LEFT, padx=(0, 22))
        ctk.CTkCheckBox(row_adv3, text="Sobrescribir archivo original", variable=self.overwrite_var).pack(side=tk.LEFT)

        row_adv4 = ctk.CTkFrame(adv_card, fg_color="transparent")
        row_adv4.pack(fill=tk.X, padx=12, pady=(6, 12))
        ctk.CTkButton(row_adv4, text="Editar Prompts y Perfil Activo (.docx/.md/.txt)", fg_color="gray30", hover_color="gray20", command=self.open_prompts_editor).pack(side=tk.LEFT)
        ctk.CTkButton(row_adv4, text="Guardar Configuración", width=165, command=self._save_config_with_feedback).pack(side=tk.RIGHT)

    # ========================================================================
    # HELPERS DE ESTADO Y EVENTOS
    # ========================================================================

    def _save_config_with_feedback(self):
        self.save_config()
        self.update_status_summary()
        messagebox.showinfo("Configuración", "Configuración guardada correctamente.")

    def update_status_summary(self):
        if not hasattr(self, "status_summary_label"):
            return
        mode = self.mode_var.get()
        if mode == "api":
            engine_txt = f"{self.api_llm_var.get()} ({self.api_model_var.get()})"
        elif mode == "ollama":
            engine_txt = f"Ollama ({self.ollama_model_var.get()})"
        else:
            m = self.cli_model_var.get().strip()
            engine_txt = f"{self.agent_var.get()} ({m})" if m else self.agent_var.get()

        author = self.comment_author_var.get().strip() or "sin nombre"
        style_lbl = self.style_label_var.get()
        style_part = "" if style_lbl.startswith("Ninguno") else f"  ·  Estilo: {style_lbl}"
        self.status_summary_label.configure(text=f"{engine_txt}  ·  Autor: {author}{style_part}")

    def update_agents_label(self, value):
        val = int(value)
        self.agents_label.configure(text=str(val))
        self.agents_var.set(val)

    def toggle_mode(self):
        mode = self.mode_var.get()
        self.cli_frame.pack_forget()
        self.api_frame.pack_forget()
        self.ollama_frame.pack_forget()
        if mode == "cli":
            self.cli_frame.pack(fill=tk.X)
        elif mode == "api":
            self.api_frame.pack(fill=tk.X)
        else:
            self.ollama_frame.pack(fill=tk.X)
            self.refresh_ollama_models()
        self.update_status_summary()

    def update_api_key_from_config(self, *args):
        llm = self.api_llm_var.get()
        keys = self.config_data.get("api_keys", {})
        self.api_key_var.set(keys.get(llm, ""))

        models = list(MODELS_JSON.get(llm, []))
        if hasattr(self, "api_model_combo"):
            self.api_model_combo.configure(values=models)
            if models and self.api_model_var.get() not in models:
                self.api_model_var.set(models[0])

        key = self.api_key_var.get().strip()
        if key:
            threading.Thread(target=self.fetch_remote_models, args=(llm, key), daemon=True).start()

    def trigger_remote_models_update(self):
        llm = self.api_llm_var.get()
        key = self.api_key_var.get().strip()
        if key:
            threading.Thread(target=self.fetch_remote_models, args=(llm, key), daemon=True).start()

    def fetch_remote_models(self, llm: str, api_key: str):
        try:
            import requests
            remote_models = []
            if llm == "Gemini":
                url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
                r = requests.get(url, timeout=5)
                if r.status_code == 200:
                    for m in r.json().get("models", []):
                        if "generateContent" in m.get("supportedGenerationMethods", []):
                            name = m.get("name", "").replace("models/", "")
                            if any(x in name for x in ["flash", "pro", "gemma", "argon"]):
                                remote_models.append(name)
            elif llm == "ChatGPT":
                url = "https://api.openai.com/v1/models"
                r = requests.get(url, headers={"Authorization": f"Bearer {api_key}"}, timeout=5)
                if r.status_code == 200:
                    valid_prefixes = ("gpt-4", "gpt-3.5", "o1", "o3", "chatgpt")
                    for m in r.json().get("data", []):
                        mid = m.get("id", "")
                        if any(mid.startswith(p) for p in valid_prefixes):
                            remote_models.append(mid)
                    remote_models.sort()

            if remote_models:
                def _update_combo():
                    if hasattr(self, "api_model_combo") and self.api_llm_var.get() == llm:
                        self.api_model_combo.configure(values=remote_models)
                        if self.api_model_var.get() not in remote_models:
                            self.api_model_var.set(remote_models[0])
                self.root.after(0, _update_combo)
        except Exception:
            pass

    def refresh_ollama_models(self):
        url = self.ollama_url_var.get().strip() or "http://localhost:11434"
        def _worker():
            try:
                from llm_client import list_ollama_models
                models = list_ollama_models(url)
                if models:
                    def _apply():
                        self.ollama_model_combo.configure(values=models)
                        if self.ollama_model_var.get() not in models:
                            self.ollama_model_var.set(models[0])
                        self.msg_queue.put(f"[Ollama] {len(models)} modelo(s) detectado(s) en {url}.\n")
                    self.root.after(0, _apply)
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True).start()

    # ========================================================================
    # PERFILES Y ESTILOS
    # ========================================================================

    def _load_builtin_profiles_into_combo(self):
        from corrector import list_builtin_profiles
        self.profile_map = {}
        labels = []
        for label, path in list_builtin_profiles():
            self.profile_map[label] = path
            labels.append(label)
        if not labels:
            labels = ["Sin perfil (predeterminado)"]
            self.profile_map[labels[0]] = ""
        self.profile_combo.configure(values=labels)
        if not self.profile_label_var.get() or self.profile_label_var.get() not in self.profile_map:
            self.profile_label_var.set(labels[0])
            self.profile_path_var.set(self.profile_map[labels[0]])

    def _select_profile_path(self, path: str):
        abs_p = os.path.abspath(path)
        for lbl, p in self.profile_map.items():
            if p and os.path.abspath(p) == abs_p:
                self.profile_label_var.set(lbl)
                self.profile_path_var.set(abs_p)
                return
        custom_lbl = f"Personalizado: {os.path.basename(abs_p)}"
        self.profile_map[custom_lbl] = abs_p
        self.profile_combo.configure(values=list(self.profile_map.keys()))
        self.profile_label_var.set(custom_lbl)
        self.profile_path_var.set(abs_p)

    def on_profile_selected(self, selected_label=None):
        lbl = selected_label or self.profile_label_var.get()
        self.profile_path_var.set(self.profile_map.get(lbl, ""))

    def browse_profile(self):
        file_path = filedialog.askopenfilename(
            title="Seleccionar Perfil / Prompt de Revisión (Word, Markdown o TXT)",
            filetypes=[
                ("Perfiles (DOCX / MD / TXT)", "*.docx *.md *.txt"),
                ("Documentos Word", "*.docx"),
                ("Markdown", "*.md"),
                ("Archivos de Texto", "*.txt"),
            ],
        )
        if file_path:
            self._select_profile_path(file_path)

    def _load_styles_into_combo(self):
        from style_manager import list_styles
        none_label = "Ninguno (predeterminado)"
        self.style_map = {none_label: ""}
        labels = [none_label]
        for label, path in list_styles():
            self.style_map[label] = path
            labels.append(label)
        self.style_combo.configure(values=labels)
        if not self.style_label_var.get() or self.style_label_var.get() not in self.style_map:
            self.style_label_var.set(none_label)
            self.style_path_var.set("")

    def _select_style_path(self, path: str):
        if not path:
            self.style_label_var.set("Ninguno (predeterminado)")
            self.style_path_var.set("")
            return
        abs_p = os.path.abspath(path)
        for lbl, p in self.style_map.items():
            if p and os.path.abspath(p) == abs_p:
                self.style_label_var.set(lbl)
                self.style_path_var.set(abs_p)
                return
        custom_lbl = f"Estilo: {os.path.basename(abs_p)}"
        self.style_map[custom_lbl] = abs_p
        self.style_combo.configure(values=list(self.style_map.keys()))
        self.style_label_var.set(custom_lbl)
        self.style_path_var.set(abs_p)

    def on_style_selected(self, selected_label=None):
        lbl = selected_label or self.style_label_var.get()
        self.style_path_var.set(self.style_map.get(lbl, ""))

    def browse_style(self):
        file_path = filedialog.askopenfilename(
            title="Seleccionar Archivo de Estilo de Escritura (MD, TXT o Word)",
            filetypes=[
                ("Estilos (MD / TXT / DOCX)", "*.md *.txt *.docx"),
                ("Markdown", "*.md"),
                ("Archivos de Texto", "*.txt"),
                ("Documentos Word", "*.docx"),
            ],
        )
        if file_path:
            self._select_style_path(file_path)

    def get_doc_type_key(self) -> str:
        p = self.profile_path_var.get().lower()
        return "capitulo_libro" if "capitulo" in p else "estadia"

    # ========================================================================
    # SELECTORES DE ARCHIVO Y MODALES
    # ========================================================================

    def browse_file(self):
        file_path = filedialog.askopenfilename(
            title="Seleccionar Documento (PDF o Word)",
            filetypes=[
                ("Documentos (PDF / Word)", "*.pdf *.docx"),
                ("Archivos PDF", "*.pdf"),
                ("Documentos Word", "*.docx"),
            ],
        )
        if file_path:
            self.input_file.set(file_path)

    def browse_guide(self):
        file_path = filedialog.askopenfilename(
            title="Seleccionar Guía, Rúbrica o Cuestionario (PDF, Word, MD o TXT)",
            filetypes=[
                ("Guías (PDF / Word / MD / TXT)", "*.pdf *.docx *.md *.txt"),
                ("Archivos PDF", "*.pdf"),
                ("Documentos Word", "*.docx"),
                ("Markdown / Texto", "*.md *.txt"),
            ],
        )
        if file_path:
            self.guide_file.set(file_path)
            self.do_guide_var.set(True)

    def clear_guide(self):
        self.guide_file.set("")
        self.do_guide_var.set(False)

    def login_antigravity(self):
        if os.name == "nt":
            os.system('start cmd /k "agy --help"')
        else:
            self.msg_queue.put("Esta función abre la terminal solo en Windows.\n")

    def open_style_creator(self):
        modal = ctk.CTkToplevel(self.root)
        modal.title("Crear Estilo de Escritura desde tus Ejemplos")
        modal.geometry("620x420")
        modal.attributes("-topmost", True)

        frame = ctk.CTkFrame(modal)
        frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)

        ctk.CTkLabel(
            frame,
            text="Aprende tu estilo desde comentarios o dictámenes previos",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).pack(anchor=tk.W, pady=(5, 4))
        ctk.CTkLabel(
            frame,
            text="Si eliges archivos .docx o .pdf que ya comentaste, Quirón extraerá automáticamente\nsus comentarios nativos. También puedes elegir .txt o .md con tus textos.",
            justify=tk.LEFT,
            text_color="gray70",
        ).pack(anchor=tk.W, pady=(0, 12))

        selected_files = []

        name_row = ctk.CTkFrame(frame, fg_color="transparent")
        name_row.pack(fill=tk.X, pady=4)
        ctk.CTkLabel(name_row, text="Nombre del estilo:", width=140, anchor="w").pack(side=tk.LEFT)
        name_var = ctk.StringVar(value="Mi Estilo")
        ctk.CTkEntry(name_row, textvariable=name_var, width=260).pack(side=tk.LEFT, padx=5)

        filter_row = ctk.CTkFrame(frame, fg_color="transparent")
        filter_row.pack(fill=tk.X, pady=4)
        ctk.CTkLabel(filter_row, text="Filtrar autor (opcional):", width=140, anchor="w").pack(side=tk.LEFT)
        author_filter_var = ctk.StringVar(value="")
        ctk.CTkEntry(
            filter_row,
            textvariable=author_filter_var,
            placeholder_text="Solo comentarios de este autor en DOCX/PDF",
            width=260,
        ).pack(side=tk.LEFT, padx=5)

        files_label = ctk.CTkLabel(frame, text="Archivos seleccionados: ninguno", justify=tk.LEFT, wraplength=540)
        files_label.pack(anchor=tk.W, pady=(10, 6))

        def pick_samples():
            paths = filedialog.askopenfilenames(
                title="Seleccionar archivos con tus comentarios o textos de muestra",
                filetypes=[
                    ("Muestras (DOCX / PDF / MD / TXT)", "*.docx *.pdf *.md *.txt"),
                    ("Documentos Word", "*.docx"),
                    ("Archivos PDF", "*.pdf"),
                    ("Markdown / Texto", "*.md *.txt"),
                ],
                parent=modal,
            )
            if paths:
                selected_files.clear()
                selected_files.extend(paths)
                names = ", ".join(os.path.basename(p) for p in selected_files)
                files_label.configure(text=f"Archivos seleccionados ({len(selected_files)}): {names}")

        ctk.CTkButton(frame, text="Seleccionar archivos de muestra...", command=pick_samples).pack(anchor=tk.W, pady=(0, 10))

        status_label = ctk.CTkLabel(frame, text="", text_color="gray70")
        status_label.pack(anchor=tk.W, pady=(4, 8))

        btn_row = ctk.CTkFrame(frame, fg_color="transparent")
        btn_row.pack(fill=tk.X, side=tk.BOTTOM, pady=(10, 0))

        def run_generation():
            if not selected_files:
                messagebox.showwarning("Atención", "Selecciona al menos un archivo de muestra.", parent=modal)
                return
            style_name = name_var.get().strip() or "Mi Estilo"
            author_filt = author_filter_var.get().strip()

            mode = self.mode_var.get()
            if mode == "api":
                api_llm = self.api_llm_var.get()
                api_key = self.api_key_var.get()
                if not api_key:
                    messagebox.showwarning("Atención", "Ingresa tu API Key en Configuración primero.", parent=modal)
                    return
                env_map = {"ChatGPT": "OPENAI_API_KEY", "Gemini": "GEMINI_API_KEY", "Claude": "ANTHROPIC_API_KEY", "Grok": "XAI_API_KEY"}
                if api_llm in env_map:
                    os.environ[env_map[api_llm]] = api_key

            from llm_client import LLMConfig
            from style_manager import generate_style_profile

            cfg = LLMConfig(
                mode=mode,
                agent_name=self.agent_var.get(),
                cli_model=self.cli_model_var.get(),
                api_llm=self.api_llm_var.get(),
                api_model=self.api_model_var.get(),
                ollama_url=self.ollama_url_var.get().strip() or "http://localhost:11434",
                ollama_model=self.ollama_model_var.get().strip(),
            )

            gen_btn.configure(state=tk.DISABLED)
            status_label.configure(text=f"Analizando tu estilo con {cfg.display_name}...")

            def _worker():
                try:
                    out_path, _ = generate_style_profile(selected_files, style_name, cfg, author_filter=author_filt)
                    def _done():
                        self._load_styles_into_combo()
                        self._select_style_path(out_path)
                        self.save_config()
                        messagebox.showinfo("Estilo creado", f"Tu estilo se guardó y activó en:\n{out_path}", parent=modal)
                        modal.destroy()
                    self.root.after(0, _done)
                except Exception as exc:
                    def _err(e=exc):
                        gen_btn.configure(state=tk.NORMAL)
                        status_label.configure(text="")
                        messagebox.showerror("Error", f"No se pudo generar el estilo:\n{e}", parent=modal)
                    self.root.after(0, _err)

            threading.Thread(target=_worker, daemon=True).start()

        gen_btn = ctk.CTkButton(btn_row, text="Generar estilo", command=run_generation, font=ctk.CTkFont(weight="bold"))
        gen_btn.pack(side=tk.RIGHT, padx=5)
        ctk.CTkButton(btn_row, text="Cancelar", command=modal.destroy, fg_color="gray30", hover_color="gray20").pack(side=tk.RIGHT, padx=5)

    def open_prompts_editor(self):
        editor = ctk.CTkToplevel(self.root)
        editor.title("Editar Perfiles y Prompts (.docx / .md / .txt)")
        editor.geometry("800x640")
        editor.attributes("-topmost", True)

        try:
            from corrector import load_prompts, read_prompt_file, save_prompt_file
            prompts = load_prompts(doc_type=self.get_doc_type_key())
            system_personality = prompts[0] if len(prompts) >= 1 else ""
            guide_prompt = prompts[-1] if len(prompts) >= 2 else ""
            active_profile_path = self.profile_path_var.get().strip()
            active_profile_text = read_prompt_file(active_profile_path) if (active_profile_path and os.path.exists(active_profile_path)) else ""
        except ImportError:
            system_personality, guide_prompt, active_profile_text, active_profile_path = "", "", "", ""
            read_prompt_file = None
            save_prompt_file = None

        main_frame = ctk.CTkFrame(editor)
        main_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)

        def load_prompt_to_widget(text_widget):
            file_path = filedialog.askopenfilename(
                title="Abrir archivo de Prompt / Perfil (DOCX, MD o TXT)",
                filetypes=[
                    ("Prompts (DOCX / MD / TXT)", "*.docx *.md *.txt"),
                    ("Documentos Word", "*.docx"),
                    ("Markdown", "*.md"),
                    ("Archivos de Texto", "*.txt"),
                ],
                parent=editor,
            )
            if file_path:
                try:
                    content = read_prompt_file(file_path) if read_prompt_file else open(file_path, "r", encoding="utf-8").read()
                    text_widget.delete("1.0", tk.END)
                    text_widget.insert(tk.END, content)
                except Exception as e:
                    messagebox.showerror("Error", f"No se pudo cargar el archivo:\n{e}", parent=editor)

        def save_widget_to_prompt(text_widget, default_path=""):
            file_path = filedialog.asksaveasfilename(
                title="Guardar Prompt / Perfil como (DOCX, MD o TXT)",
                initialfile=os.path.basename(default_path) if default_path else "",
                defaultextension=".md",
                filetypes=[
                    ("Markdown", "*.md"),
                    ("Documento Word", "*.docx"),
                    ("Archivo de Texto", "*.txt"),
                ],
                parent=editor,
            )
            if file_path:
                try:
                    content = text_widget.get("1.0", tk.END).strip()
                    if save_prompt_file:
                        save_prompt_file(file_path, content)
                    else:
                        with open(file_path, "w", encoding="utf-8") as f:
                            f.write(content)
                    messagebox.showinfo("Guardado", f"El archivo se guardó correctamente en:\n{file_path}", parent=editor)
                    return file_path
                except Exception as e:
                    messagebox.showerror("Error", f"No se pudo guardar el archivo:\n{e}", parent=editor)
            return None

        tabview = ctk.CTkTabview(main_frame)
        tabview.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        tab_profile = tabview.add("Perfil Activo")
        tab_spelling = tabview.add("Corrector Ortográfico")
        tab_guide = tabview.add("Guía / Rúbrica (TXT)")

        # Perfil Activo
        header_0 = ctk.CTkFrame(tab_profile, fg_color="transparent")
        header_0.pack(fill=tk.X, pady=(5, 5))
        lbl_prof = f"Perfil activo: {os.path.basename(active_profile_path)}" if active_profile_path else "Perfil activo:"
        ctk.CTkLabel(header_0, text=lbl_prof, font=ctk.CTkFont(weight="bold")).pack(side=tk.LEFT)
        btns_0 = ctk.CTkFrame(header_0, fg_color="transparent")
        btns_0.pack(side=tk.RIGHT)
        ctk.CTkButton(btns_0, text="Abrir (.docx/.md/.txt)", width=145, command=lambda: load_prompt_to_widget(profile_text)).pack(side=tk.LEFT, padx=(0, 5))
        def _save_profile_as():
            saved = save_widget_to_prompt(profile_text, default_path=active_profile_path)
            if saved:
                self._select_profile_path(saved)
        ctk.CTkButton(btns_0, text="Guardar como...", width=120, command=_save_profile_as).pack(side=tk.LEFT)
        profile_text = ctk.CTkTextbox(tab_profile, wrap=tk.WORD, font=("Consolas", 12))
        profile_text.pack(fill=tk.BOTH, expand=True, pady=(0, 5))
        profile_text.insert(tk.END, active_profile_text)

        # Ortografía
        header_1 = ctk.CTkFrame(tab_spelling, fg_color="transparent")
        header_1.pack(fill=tk.X, pady=(5, 5))
        ctk.CTkLabel(header_1, text="Personalidad del Corrector Ortográfico:", font=ctk.CTkFont(weight="bold")).pack(side=tk.LEFT)
        btns_1 = ctk.CTkFrame(header_1, fg_color="transparent")
        btns_1.pack(side=tk.RIGHT)
        ctk.CTkButton(btns_1, text="Abrir (.docx/.md/.txt)", width=145, command=lambda: load_prompt_to_widget(system_text)).pack(side=tk.LEFT, padx=(0, 5))
        ctk.CTkButton(btns_1, text="Guardar (.docx/.md/.txt)", width=155, command=lambda: save_widget_to_prompt(system_text)).pack(side=tk.LEFT)
        system_text = ctk.CTkTextbox(tab_spelling, wrap=tk.WORD, font=("Consolas", 12))
        system_text.pack(fill=tk.BOTH, expand=True, pady=(0, 5))
        system_text.insert(tk.END, system_personality)

        # Guía
        header_2 = ctk.CTkFrame(tab_guide, fg_color="transparent")
        header_2.pack(fill=tk.X, pady=(5, 5))
        ctk.CTkLabel(header_2, text="Prompt para Guía / Rúbrica / Cuestionario (TXT):", font=ctk.CTkFont(weight="bold")).pack(side=tk.LEFT)
        btns_2 = ctk.CTkFrame(header_2, fg_color="transparent")
        btns_2.pack(side=tk.RIGHT)
        ctk.CTkButton(btns_2, text="Abrir (.docx/.md/.txt)", width=145, command=lambda: load_prompt_to_widget(guide_text)).pack(side=tk.LEFT, padx=(0, 5))
        ctk.CTkButton(btns_2, text="Guardar (.docx/.md/.txt)", width=155, command=lambda: save_widget_to_prompt(guide_text)).pack(side=tk.LEFT)
        guide_text = ctk.CTkTextbox(tab_guide, wrap=tk.WORD, font=("Consolas", 12))
        guide_text.pack(fill=tk.BOTH, expand=True, pady=(0, 5))
        guide_text.insert(tk.END, guide_prompt)

        def save_prompts():
            new_system = system_text.get("1.0", tk.END).strip()
            new_guide = guide_text.get("1.0", tk.END).strip()
            new_profile_content = profile_text.get("1.0", tk.END).strip()
            prompts_data = {
                "system_personality": new_system,
                "guide_prompt": new_guide,
            }
            try:
                base_dir = os.path.dirname(os.path.abspath(__file__))
                with open(os.path.join(base_dir, "prompts.json"), "w", encoding="utf-8") as f:
                    json.dump(prompts_data, f, indent=4, ensure_ascii=False)
                if active_profile_path and new_profile_content and save_prompt_file:
                    save_prompt_file(active_profile_path, new_profile_content)
                messagebox.showinfo("Guardado", "Los perfiles y prompts han sido guardados exitosamente.", parent=editor)
                editor.destroy()
            except Exception as e:
                messagebox.showerror("Error", f"No se pudieron guardar los perfiles:\n{e}", parent=editor)

        btn_frame = ctk.CTkFrame(main_frame, fg_color="transparent")
        btn_frame.pack(fill=tk.X, pady=8)
        ctk.CTkButton(btn_frame, text="Guardar", command=save_prompts, font=ctk.CTkFont(weight="bold")).pack(side=tk.RIGHT, padx=5)
        ctk.CTkButton(btn_frame, text="Cancelar", command=editor.destroy, fg_color="gray30", hover_color="gray20").pack(side=tk.RIGHT, padx=5)

    # ========================================================================
    # EJECUCIÓN Y CONSOLA
    # ========================================================================

    def process_queue(self):
        while not self.msg_queue.empty():
            msg = self.msg_queue.get()
            self.console_text.configure(state=tk.NORMAL)
            self.console_text.insert(tk.END, msg)
            self.console_text.see(tk.END)
            self.console_text.configure(state=tk.DISABLED)
        self.root.after(100, self.process_queue)

    def update_gui_progress(self, current, total):
        def _update():
            if total > 0:
                pct = current / total
                self.progress_bar.set(pct)
                self.progress_label.configure(text=f"{current}/{total} páginas ({pct * 100:.1f}%)")
            else:
                self.progress_bar.set(0)
                self.progress_label.configure(text="0/0 páginas (0.0%)")
        self.root.after(0, _update)

    def run_correction_thread(
        self,
        input_path,
        output_path,
        num_agents,
        agent_name,
        mode,
        api_llm,
        api_model,
        do_spelling,
        do_methodology,
        do_guide,
        guide_path,
        cli_model="",
        skip_first_pages=0,
        doc_type="estadia",
        comment_author="Quirón",
        ollama_url="http://localhost:11434",
        ollama_model="",
        use_guide_agents=False,
        profile_path="",
        style_path="",
    ):
        try:
            corregir_reporte_pdf(
                input_path,
                output_path,
                num_agents,
                agent_name,
                mode,
                api_llm,
                api_model,
                do_spelling=do_spelling,
                do_methodology=do_methodology,
                do_guide=do_guide,
                guide_path=guide_path,
                cli_model=cli_model,
                skip_first_pages=skip_first_pages,
                doc_type=doc_type,
                comment_author=comment_author,
                ollama_url=ollama_url,
                ollama_model=ollama_model,
                use_guide_agents=use_guide_agents,
                profile_path=profile_path,
                style_path=style_path,
                stop_event=self.stop_event,
                progress_callback=self.update_gui_progress,
            )
            if self.stop_event.is_set():
                self.msg_queue.put("\n>>> PROCESO DETENIDO POR EL USUARIO <<<\n")
            else:
                self.msg_queue.put("\n>>> PROCESO FINALIZADO CON ÉXITO <<<\n")
                messagebox.showinfo("Completado", "El documento ha sido procesado exitosamente.")
            self.save_config()
        except Exception as e:
            self.msg_queue.put(f"\n[ERROR CRÍTICO] {e}\n")
            messagebox.showerror("Error", f"Ocurrió un error inesperado:\n{e}")
        finally:
            self.run_button.configure(state=tk.NORMAL)
            self.stop_button.configure(state=tk.DISABLED)

    def stop_correction(self):
        self.stop_event.set()
        self.stop_button.configure(state=tk.DISABLED)
        self.msg_queue.put("\n>>> DETENIENDO PROCESOS, POR FAVOR ESPERE... <<<\n")

    def start_correction(self):
        input_path = self.input_file.get()
        if not input_path or not os.path.exists(input_path):
            messagebox.showwarning("Atención", "Por favor, selecciona un archivo PDF o DOCX válido.")
            return

        num_agents = max(1, int(self.agents_var.get()))
        mode = self.mode_var.get()
        api_llm = ""
        api_model = ""
        agent_name = ""
        cli_model = ""
        ollama_url = self.ollama_url_var.get().strip() or "http://localhost:11434"
        ollama_model = self.ollama_model_var.get().strip()

        if mode == "api":
            api_llm = self.api_llm_var.get()
            api_model = self.api_model_var.get()
            api_key = self.api_key_var.get()
            if not api_key:
                messagebox.showwarning("Atención", "Por favor, ingresa tu API Key en la pestaña Configuración.")
                self.tabview.set("Configuración")
                return
            env_map = {
                "ChatGPT": "OPENAI_API_KEY",
                "Gemini": "GEMINI_API_KEY",
                "Claude": "ANTHROPIC_API_KEY",
                "Grok": "XAI_API_KEY",
            }
            if api_llm in env_map:
                os.environ[env_map[api_llm]] = api_key
        elif mode == "ollama":
            if not ollama_model:
                messagebox.showwarning("Atención", "Por favor, selecciona un modelo de Ollama en Configuración.")
                self.tabview.set("Configuración")
                return
        else:
            agent_name = self.agent_var.get()
            cli_model = self.cli_model_var.get()

        self.save_config()

        if self.overwrite_var.get():
            output_path = input_path
        else:
            base, ext = os.path.splitext(input_path)
            output_path = f"{base}_corregido{ext}"

        guide_path = self.guide_file.get().strip()
        do_spelling = self.do_spelling_var.get()
        do_methodology = self.do_methodology_var.get()
        do_guide = self.do_guide_var.get()

        if do_guide and (not guide_path or not os.path.exists(guide_path)):
            messagebox.showwarning("Atención", "Activaste 'Evaluación con Guía (TXT)', pero no seleccionaste un archivo de Guía/Rúbrica válido.")
            return

        if not do_spelling and not do_methodology and not do_guide:
            messagebox.showwarning("Atención", "Activa al menos una tarea (Ortografía, Revisión de Contenido o Evaluación con Guía).")
            return

        try:
            skip_first_pages = max(0, int(self.num_skip_pages_var.get().strip() or "0"))
        except ValueError:
            skip_first_pages = 0

        doc_type = self.get_doc_type_key()
        profile_path = self.profile_path_var.get().strip()
        style_path = self.style_path_var.get().strip()
        comment_author = self.comment_author_var.get().strip()
        use_guide_agents = self.use_guide_agents_var.get()

        self.console_text.configure(state=tk.NORMAL)
        self.console_text.delete(1.0, tk.END)
        self.console_text.configure(state=tk.DISABLED)
        self.update_gui_progress(0, 0)

        self.stop_event.clear()
        self.run_button.configure(state=tk.DISABLED)
        self.stop_button.configure(state=tk.NORMAL)

        self.msg_queue.put(f"Archivo: {input_path}\n")
        if do_spelling or do_methodology:
            self.msg_queue.put(f"Salida anotada: {output_path}\n")
        if do_guide:
            self.msg_queue.put(f"Guía / Rúbrica: {guide_path}\n")
        self.msg_queue.put(f"Perfil: {self.profile_label_var.get()}\n")
        if style_path:
            self.msg_queue.put(f"Estilo de escritura: {self.style_label_var.get()}\n")
        self.msg_queue.put(f"Autor en comentarios: {comment_author if comment_author else '(sin nombre)'}\n")
        if skip_first_pages > 0:
            self.msg_queue.put(f"Omitiendo primeras {skip_first_pages} páginas...\n")

        thread = threading.Thread(
            target=self.run_correction_thread,
            args=(
                input_path,
                output_path,
                num_agents,
                agent_name,
                mode,
                api_llm,
                api_model,
                do_spelling,
                do_methodology,
                do_guide,
                guide_path,
                cli_model,
                skip_first_pages,
                doc_type,
                comment_author,
                ollama_url,
                ollama_model,
                use_guide_agents,
                profile_path,
                style_path,
            ),
            daemon=True,
        )
        thread.start()


if __name__ == "__main__":
    ctk.set_appearance_mode("System")
    ctk.set_default_color_theme("blue")
    root = ctk.CTk()
    app = QuironGUI(root)
    root.mainloop()
