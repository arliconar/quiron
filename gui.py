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

ctk.set_appearance_mode("System")  # Modes: "System" (standard), "Dark", "Light"
ctk.set_default_color_theme("blue")  # Themes: "blue" (standard), "green", "dark-blue"

class StdoutRedirector:
    def __init__(self, text_widget, msg_queue):
        self.text_widget = text_widget
        self.msg_queue = msg_queue

    def write(self, string):
        self.msg_queue.put(string)

    def flush(self):
        pass

DOC_TYPE_LABELS = {
    "estadia": "Reporte de Estadía / Tesis",
    "capitulo_libro": "Capítulo de Libro",
}
DOC_TYPE_FROM_LABEL = {v: k for k, v in DOC_TYPE_LABELS.items()}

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

class QuironGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Quirón - Corrector de Documentos Académicos (PDF / DOCX)")
        self.root.geometry("760x820")
        self.root.minsize(700, 680)
        self.root.resizable(True, True)
        
        self.stop_event = threading.Event()
        self.input_file = ctk.StringVar()
        self.guide_file = ctk.StringVar()
        self.profile_map = {}  # label -> abs path
        self.profile_label_var = ctk.StringVar(value="")
        self.profile_path_var = ctk.StringVar(value="")
        self.style_map = {}  # label -> abs path
        self.style_label_var = ctk.StringVar(value="Ninguno (predeterminado)")
        self.style_path_var = ctk.StringVar(value="")
        self.doc_type_label_var = ctk.StringVar(value=DOC_TYPE_LABELS["estadia"])
        self.agents_var = ctk.IntVar(value=10)
        self.overwrite_var = ctk.BooleanVar(value=False)
        self.do_spelling_var = ctk.BooleanVar(value=True)
        self.do_methodology_var = ctk.BooleanVar(value=True)
        self.do_guide_var = ctk.BooleanVar(value=False)
        self.use_guide_agents_var = ctk.BooleanVar(value=False)
        self.mode_var = ctk.StringVar(value="cli") # 'cli', 'api' o 'ollama'
        self.agent_var = ctk.StringVar(value="Antigravity")
        self.cli_model_var = ctk.StringVar(value=CLI_MODELS[0])
        self.ollama_url_var = ctk.StringVar(value="http://localhost:11434")
        self.ollama_model_var = ctk.StringVar(value="llama3.1")
        self.skip_first_pages_var = ctk.BooleanVar(value=False)
        self.num_skip_pages_var = ctk.StringVar(value="10")
        self.use_custom_author_var = ctk.BooleanVar(value=False)
        self.comment_author_var = ctk.StringVar(value="")
        
        self.api_llm_var = ctk.StringVar(value="ChatGPT")
        self.api_model_var = ctk.StringVar(value="gpt-4o-mini")
        self.api_key_var = ctk.StringVar()
        
        self.config_data = self.load_config()
        
        self.msg_queue = queue.Queue()
        
        self.create_widgets()
        
        self.apply_config()
        
        self.root.after(100, self.process_queue)
        
        # Redirigir stdout y stderr
        sys.stdout = StdoutRedirector(self.console_text, self.msg_queue)
        sys.stderr = StdoutRedirector(self.console_text, self.msg_queue)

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
            
        self.config_data["last_llm"] = llm
        self.config_data["last_model"] = self.api_model_var.get()
        self.config_data["last_agent"] = self.agent_var.get()
        self.config_data["cli_model"] = self.cli_model_var.get()
        self.config_data["mode"] = self.mode_var.get()
        self.config_data["doc_type"] = self.get_doc_type_key()
        self.config_data["profile_path"] = self.profile_path_var.get().strip()
        self.config_data["style_path"] = self.style_path_var.get().strip()
        self.config_data["use_custom_author"] = self.use_custom_author_var.get()
        self.config_data["comment_author"] = self.comment_author_var.get().strip()
        self.config_data["ollama_url"] = self.ollama_url_var.get().strip()
        self.config_data["ollama_model"] = self.ollama_model_var.get().strip()
        self.config_data["use_guide_agents"] = self.use_guide_agents_var.get()
        
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self.config_data, f, indent=4)
        except Exception as e:
            print(f"Error guardando configuración: {e}", file=sys.stderr)

    def apply_config(self):
        if "mode" in self.config_data:
            self.mode_var.set(self.config_data["mode"])
        if "last_agent" in self.config_data:
            saved_agent = self.config_data["last_agent"]
            if saved_agent not in ("Antigravity", "Claude Code"):
                saved_agent = "Antigravity"
            self.agent_var.set(saved_agent)
        if "cli_model" in self.config_data:
            saved_cli = self.config_data["cli_model"]
            if saved_cli in LEGACY_CLI_MODELS:
                saved_cli = CLI_MODELS[0]
            self.cli_model_var.set(saved_cli)
        if "last_llm" in self.config_data:
            self.api_llm_var.set(self.config_data["last_llm"])
        if "last_model" in self.config_data:
            self.api_model_var.set(self.config_data["last_model"])
        if "doc_type" in self.config_data:
            dt = self.config_data["doc_type"]
            self.doc_type_label_var.set(DOC_TYPE_LABELS.get(dt, DOC_TYPE_LABELS["estadia"]))
        if "profile_path" in self.config_data and self.config_data["profile_path"]:
            saved_p = self.config_data["profile_path"]
            if os.path.exists(saved_p):
                self._select_profile_path(saved_p)
        if "style_path" in self.config_data and self.config_data["style_path"]:
            saved_s = self.config_data["style_path"]
            if os.path.exists(saved_s):
                self._select_style_path(saved_s)
        if "use_custom_author" in self.config_data:
            self.use_custom_author_var.set(bool(self.config_data["use_custom_author"]))
        if "comment_author" in self.config_data:
            self.comment_author_var.set(str(self.config_data["comment_author"]))
        if "ollama_url" in self.config_data and self.config_data["ollama_url"]:
            self.ollama_url_var.set(str(self.config_data["ollama_url"]))
        if "ollama_model" in self.config_data and self.config_data["ollama_model"]:
            self.ollama_model_var.set(str(self.config_data["ollama_model"]))
        if "use_guide_agents" in self.config_data:
            self.use_guide_agents_var.set(bool(self.config_data["use_guide_agents"]))
        self.toggle_mode()
        self.toggle_custom_author()
        self.on_doc_type_change()

    def update_api_key_from_config(self, *args):
        llm = self.api_llm_var.get()
        keys = self.config_data.get("api_keys", {})
        self.api_key_var.set(keys.get(llm, ""))
        
        # Actualizar modelos disponibles (por defecto de diccionario)
        models = list(MODELS_JSON.get(llm, []))
        if hasattr(self, 'api_model_combo'):
            self.api_model_combo.configure(values=models)
            if models and not self.api_model_var.get():
                self.api_model_var.set(models[0])

        # Consultar modelos actualizados directamente a la API en segundo plano
        key = self.api_key_var.get().strip()
        if key:
            threading.Thread(target=self.fetch_remote_models, args=(llm, key), daemon=True).start()

    def trigger_remote_models_update(self):
        llm = self.api_llm_var.get()
        key = self.api_key_var.get().strip()
        if key:
            threading.Thread(target=self.fetch_remote_models, args=(llm, key), daemon=True).start()

    def fetch_remote_models(self, llm: str, api_key: str):
        """Consulta en vivo a la API oficial la lista de modelos compatibles."""
        try:
            import requests
            remote_models = []
            if llm == "Gemini":
                url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
                r = requests.get(url, timeout=5)
                if r.status_code == 200:
                    data = r.json()
                    for m in data.get("models", []):
                        methods = m.get("supportedGenerationMethods", [])
                        if "generateContent" in methods:
                            name = m.get("name", "").replace("models/", "")
                            if any(x in name for x in ["flash", "pro", "gemma", "argon"]):
                                remote_models.append(name)
            elif llm == "ChatGPT":
                url = "https://api.openai.com/v1/models"
                headers = {"Authorization": f"Bearer {api_key}"}
                r = requests.get(url, headers=headers, timeout=5)
                if r.status_code == 200:
                    data = r.json()
                    valid_prefixes = ("gpt-4", "gpt-3.5", "o1", "o3", "chatgpt")
                    for m in data.get("data", []):
                        mid = m.get("id", "")
                        if any(mid.startswith(p) for p in valid_prefixes):
                            remote_models.append(mid)
                    remote_models.sort()

            if remote_models:
                def _update_combo():
                    if hasattr(self, 'api_model_combo') and self.api_llm_var.get() == llm:
                        self.api_model_combo.configure(values=remote_models)
                        current_sel = self.api_model_var.get()
                        if current_sel not in remote_models and remote_models:
                            self.api_model_var.set(remote_models[0])
                self.root.after(0, _update_combo)
        except Exception:
            pass

    def create_widgets(self):
        # Frame principal
        main_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        main_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)
        
        # --- Sección 1: Selección de Archivo ---
        file_frame = ctk.CTkFrame(main_frame)
        file_frame.pack(fill=tk.X, pady=(0, 10))
        file_frame.grid_columnconfigure(1, weight=1)
        
        file_title = ctk.CTkLabel(file_frame, text="1. Selección de Archivos", font=ctk.CTkFont(size=14, weight="bold"))
        file_title.grid(row=0, column=0, columnspan=3, sticky=tk.W, padx=10, pady=(10, 5))
        
        ctk.CTkLabel(file_frame, text="Documento (PDF / DOCX):").grid(row=1, column=0, sticky=tk.W, padx=10, pady=5)
        self.file_entry = ctk.CTkEntry(file_frame, textvariable=self.input_file, state='readonly')
        self.file_entry.grid(row=1, column=1, sticky="ew", padx=5, pady=5)
        
        ctk.CTkButton(file_frame, text="Buscar archivo...", command=self.browse_file, width=120).grid(row=1, column=2, padx=10, pady=5)

        ctk.CTkLabel(file_frame, text="Guía / Rúbrica (PDF / DOCX / MD / TXT):").grid(row=2, column=0, sticky=tk.W, padx=10, pady=(5, 10))
        self.guide_entry = ctk.CTkEntry(file_frame, textvariable=self.guide_file, state='readonly')
        self.guide_entry.grid(row=2, column=1, sticky="ew", padx=5, pady=(5, 10))
        
        ctk.CTkButton(file_frame, text="Buscar Guía...", command=self.browse_guide, width=130).grid(row=2, column=2, padx=10, pady=(5, 10))
        
        # --- Sección 2: Opciones de Corrección ---
        options_frame = ctk.CTkFrame(main_frame)
        options_frame.pack(fill=tk.X, pady=(0, 10))
        
        options_title = ctk.CTkLabel(options_frame, text="2. Opciones de Ejecución", font=ctk.CTkFont(size=14, weight="bold"))
        options_title.grid(row=0, column=0, columnspan=2, sticky=tk.W, padx=10, pady=(10, 5))

        # Perfil de revisión (.md / .txt / .docx)
        ctk.CTkLabel(options_frame, text="Perfil de revisión:").grid(row=1, column=0, sticky=tk.W, padx=10, pady=5)
        profile_row = ctk.CTkFrame(options_frame, fg_color="transparent")
        profile_row.grid(row=1, column=1, sticky=tk.W, pady=5)
        self.profile_combo = ctk.CTkComboBox(
            profile_row,
            variable=self.profile_label_var,
            values=[],
            state='readonly',
            width=290,
            command=self.on_profile_selected,
        )
        self.profile_combo.pack(side=tk.LEFT, padx=(0, 8))
        ctk.CTkButton(profile_row, text="Cargar perfil (.docx/.md/.txt)", width=185, command=self.browse_profile).pack(side=tk.LEFT)
        self._load_builtin_profiles_into_combo()

        # Estilo de escritura (.md / .txt / .docx)
        ctk.CTkLabel(options_frame, text="Estilo de escritura:").grid(row=2, column=0, sticky=tk.W, padx=10, pady=5)
        style_row = ctk.CTkFrame(options_frame, fg_color="transparent")
        style_row.grid(row=2, column=1, sticky=tk.W, pady=5)
        self.style_combo = ctk.CTkComboBox(
            style_row,
            variable=self.style_label_var,
            values=[],
            state='readonly',
            width=230,
            command=self.on_style_selected,
        )
        self.style_combo.pack(side=tk.LEFT, padx=(0, 6))
        ctk.CTkButton(style_row, text="Crear desde ejemplos...", width=155, command=self.open_style_creator).pack(side=tk.LEFT, padx=(0, 6))
        ctk.CTkButton(style_row, text="Cargar...", width=85, command=self.browse_style).pack(side=tk.LEFT)
        self._load_styles_into_combo()
        
        # Tareas
        ctk.CTkLabel(options_frame, text="Tareas:").grid(row=3, column=0, sticky=tk.W, padx=10, pady=5)
        tasks_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
        tasks_frame.grid(row=3, column=1, sticky=tk.W, pady=5)
        ctk.CTkCheckBox(tasks_frame, text="Ortografía", variable=self.do_spelling_var).pack(side=tk.LEFT, padx=(0, 15))
        self.methodology_cb = ctk.CTkCheckBox(tasks_frame, text="Revisión de Contenido", variable=self.do_methodology_var)
        self.methodology_cb.pack(side=tk.LEFT, padx=(0, 15))
        ctk.CTkCheckBox(tasks_frame, text="Evaluar con Guía (TXT)", variable=self.do_guide_var).pack(side=tk.LEFT, padx=(0, 6))
        
        # Agentes y Modo
        ctk.CTkLabel(options_frame, text="Modo:").grid(row=4, column=0, sticky=tk.W, padx=10, pady=5)
        mode_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
        mode_frame.grid(row=4, column=1, sticky=tk.W, pady=5)
        
        ctk.CTkRadioButton(mode_frame, text="CLI Local (agy, claude)", variable=self.mode_var, value="cli", command=self.toggle_mode).pack(side=tk.LEFT, padx=(0, 10))
        ctk.CTkRadioButton(mode_frame, text="API Directa", variable=self.mode_var, value="api", command=self.toggle_mode).pack(side=tk.LEFT, padx=(0, 10))
        ctk.CTkRadioButton(mode_frame, text="Local (Ollama)", variable=self.mode_var, value="ollama", command=self.toggle_mode).pack(side=tk.LEFT, padx=(0, 10))
        
        ctk.CTkLabel(options_frame, text="Hilos paralelos:").grid(row=5, column=0, sticky=tk.W, padx=10, pady=5)
        
        agents_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
        agents_frame.grid(row=5, column=1, sticky=tk.W, pady=5)
        self.agents_label = ctk.CTkLabel(agents_frame, text=f"{self.agents_var.get()}")
        self.agents_label.pack(side=tk.LEFT, padx=(0, 5))
        agents_slider = ctk.CTkSlider(agents_frame, from_=1, to=50, variable=self.agents_var, command=self.update_agents_label)
        agents_slider.pack(side=tk.LEFT)
        
        # CLI Frame
        self.cli_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
        ctk.CTkLabel(self.cli_frame, text="Agente CLI:").grid(row=0, column=0, sticky=tk.W, pady=5)
        self.agent_combo = ctk.CTkComboBox(self.cli_frame, variable=self.agent_var, values=["Antigravity", "Claude Code"], state='readonly', width=180)
        self.agent_combo.grid(row=0, column=1, sticky=tk.W, padx=10)
        
        ctk.CTkLabel(self.cli_frame, text="Modelo CLI:").grid(row=1, column=0, sticky=tk.W, pady=5)
        self.cli_model_combo = ctk.CTkComboBox(
            self.cli_frame,
            variable=self.cli_model_var,
            values=CLI_MODELS,
            state='normal',
            width=250
        )
        self.cli_model_combo.grid(row=1, column=1, sticky=tk.W, padx=10)
        
        # API Frame
        self.api_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
        
        ctk.CTkLabel(self.api_frame, text="Proveedor LLM:").grid(row=0, column=0, sticky=tk.W, pady=5)
        self.api_llm_combo = ctk.CTkComboBox(self.api_frame, variable=self.api_llm_var, values=list(MODELS_JSON.keys()), state='readonly', width=150)
        self.api_llm_combo.grid(row=0, column=1, sticky=tk.W, padx=10)
        
        ctk.CTkLabel(self.api_frame, text="Modelo API:").grid(row=1, column=0, sticky=tk.W, pady=5)
        self.api_model_combo = ctk.CTkComboBox(self.api_frame, variable=self.api_model_var, state='normal', width=220)
        self.api_model_combo.grid(row=1, column=1, sticky=tk.W, padx=10)
        
        ctk.CTkLabel(self.api_frame, text="API Key:").grid(row=2, column=0, sticky=tk.W, pady=5)
        self.api_key_entry = ctk.CTkEntry(self.api_frame, textvariable=self.api_key_var, show="*", width=250)
        self.api_key_entry.grid(row=2, column=1, sticky=tk.W, padx=10)
        self.api_key_entry.bind("<FocusOut>", lambda e: self.trigger_remote_models_update())
        self.api_key_entry.bind("<Return>", lambda e: self.trigger_remote_models_update())
        
        self.api_llm_var.trace_add('write', self.update_api_key_from_config)
        self.update_api_key_from_config()
        
        # Ollama Frame (100% local / confidencial)
        self.ollama_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
        ctk.CTkLabel(self.ollama_frame, text="URL Ollama:").grid(row=0, column=0, sticky=tk.W, pady=5)
        self.ollama_url_entry = ctk.CTkEntry(self.ollama_frame, textvariable=self.ollama_url_var, width=220)
        self.ollama_url_entry.grid(row=0, column=1, sticky=tk.W, padx=10)
        ctk.CTkButton(self.ollama_frame, text="Detectar modelos", width=130, command=self.refresh_ollama_models).grid(row=0, column=2, padx=5)

        ctk.CTkLabel(self.ollama_frame, text="Modelo Ollama:").grid(row=1, column=0, sticky=tk.W, pady=5)
        self.ollama_model_combo = ctk.CTkComboBox(
            self.ollama_frame,
            variable=self.ollama_model_var,
            values=["llama3.1", "qwen2.5:14b", "mistral", "gemma3"],
            state='normal',
            width=220,
        )
        self.ollama_model_combo.grid(row=1, column=1, sticky=tk.W, padx=10)

        # Colocar frames dinámicos
        self.cli_frame.grid(row=6, column=0, columnspan=2, sticky=tk.W, padx=10, pady=5)
        self.api_frame.grid(row=7, column=0, columnspan=2, sticky=tk.W, padx=10, pady=5)
        self.ollama_frame.grid(row=8, column=0, columnspan=2, sticky=tk.W, padx=10, pady=5)
        
        # Omitir páginas iniciales
        skip_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
        skip_frame.grid(row=9, column=0, columnspan=2, sticky=tk.W, padx=10, pady=5)
        self.skip_cb = ctk.CTkCheckBox(skip_frame, text="Cortar/Omitir primeras páginas (desde la 1 hasta la:", variable=self.skip_first_pages_var, command=self.toggle_skip_pages)
        self.skip_cb.pack(side=tk.LEFT, padx=(0, 5))
        self.skip_entry = ctk.CTkEntry(skip_frame, textvariable=self.num_skip_pages_var, width=60, state='disabled')
        self.skip_entry.pack(side=tk.LEFT, padx=(0, 5))
        ctk.CTkLabel(skip_frame, text=")").pack(side=tk.LEFT)

        # Autor personalizado en comentarios (quitar nombre 'Quirón')
        author_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
        author_frame.grid(row=10, column=0, columnspan=2, sticky=tk.W, padx=10, pady=5)
        self.custom_author_cb = ctk.CTkCheckBox(
            author_frame,
            text="Quitar 'Quirón' en comentarios y usar autor:",
            variable=self.use_custom_author_var,
            command=self.toggle_custom_author,
        )
        self.custom_author_cb.pack(side=tk.LEFT, padx=(0, 8))
        self.custom_author_entry = ctk.CTkEntry(
            author_frame,
            textvariable=self.comment_author_var,
            placeholder_text="Nombre del revisor (o vacío)",
            width=220,
            state='disabled',
        )
        self.custom_author_entry.pack(side=tk.LEFT)

        # Agentes dinámicos por guía + Sobrescribir
        extra_flags_frame = ctk.CTkFrame(options_frame, fg_color="transparent")
        extra_flags_frame.grid(row=11, column=0, columnspan=2, sticky=tk.W, padx=10, pady=(5, 10))
        ctk.CTkCheckBox(
            extra_flags_frame,
            text="Crear agentes especializados según la guía",
            variable=self.use_guide_agents_var,
        ).pack(side=tk.LEFT, padx=(0, 20))
        ctk.CTkCheckBox(
            extra_flags_frame,
            text="Sobrescribir archivo original",
            variable=self.overwrite_var,
        ).pack(side=tk.LEFT)
        
        # --- Sección 3: Acciones ---
        action_frame = ctk.CTkFrame(main_frame, fg_color="transparent")
        action_frame.pack(fill=tk.X, pady=(0, 10))
        
        self.run_button = ctk.CTkButton(action_frame, text="Iniciar Corrección", command=self.start_correction, font=ctk.CTkFont(weight="bold"))
        self.run_button.pack(side=tk.RIGHT, padx=5)
        
        self.stop_button = ctk.CTkButton(action_frame, text="Detener", command=self.stop_correction, fg_color="#C62828", hover_color="#B71C1C", font=ctk.CTkFont(weight="bold"), state=tk.DISABLED)
        self.stop_button.pack(side=tk.RIGHT, padx=5)
        
        self.terminal_button = ctk.CTkButton(action_frame, text="Terminal Antigravity", command=self.login_antigravity, fg_color="gray30", hover_color="gray20")
        self.terminal_button.pack(side=tk.RIGHT, padx=5)

        self.prompts_button = ctk.CTkButton(action_frame, text="Editar Perfiles (Prompts)", command=self.open_prompts_editor, fg_color="gray30", hover_color="gray20")
        self.prompts_button.pack(side=tk.LEFT, padx=5)
        
        # --- Sección 4: Consola ---
        console_frame = ctk.CTkFrame(main_frame)
        console_frame.pack(fill=tk.BOTH, expand=True)
        
        console_header = ctk.CTkFrame(console_frame, fg_color="transparent")
        console_header.pack(fill=tk.X, padx=10, pady=(10, 5))
        
        console_title = ctk.CTkLabel(console_header, text="Consola de Progreso", font=ctk.CTkFont(size=14, weight="bold"))
        console_title.pack(side=tk.LEFT)
        
        self.progress_label = ctk.CTkLabel(console_header, text="0/0 páginas (0.0%)", font=ctk.CTkFont(size=12, weight="bold"))
        self.progress_label.pack(side=tk.RIGHT)
        
        self.progress_bar = ctk.CTkProgressBar(console_frame)
        self.progress_bar.pack(fill=tk.X, padx=10, pady=(0, 5))
        self.progress_bar.set(0)
        
        self.console_text = ctk.CTkTextbox(console_frame, wrap=tk.WORD, state=tk.DISABLED, font=("Consolas", 12))
        self.console_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

    def update_agents_label(self, value):
        self.agents_label.configure(text=f"{int(value)}")
        self.agents_var.set(int(value))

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
        vals = list(self.profile_map.keys())
        self.profile_combo.configure(values=vals)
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
            ]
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
            ]
        )
        if file_path:
            self._select_style_path(file_path)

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
                    messagebox.showwarning("Atención", "Ingresa tu API Key en la ventana principal primero.", parent=modal)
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
                        messagebox.showinfo(
                            "Estilo creado",
                            f"Tu estilo se guardó y activó correctamente en:\n{out_path}",
                            parent=modal,
                        )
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

    def get_doc_type_key(self) -> str:
        p = self.profile_path_var.get().lower()
        if "capitulo" in p:
            return "capitulo_libro"
        return DOC_TYPE_FROM_LABEL.get(self.doc_type_label_var.get(), "estadia")

    def on_doc_type_change(self, *args):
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
                else:
                    self.msg_queue.put(f"[Ollama] No se detectaron modelos en {url} (verifica que Ollama esté iniciado).\n")
            except Exception as e:
                self.msg_queue.put(f"[Ollama] Error consultando modelos: {e}\n")
        threading.Thread(target=_worker, daemon=True).start()

    def toggle_mode(self):
        mode = self.mode_var.get()
        self.cli_frame.grid_remove()
        self.api_frame.grid_remove()
        self.ollama_frame.grid_remove()
        if mode == "cli":
            self.cli_frame.grid(row=6, column=0, columnspan=2, sticky=tk.W, padx=10, pady=5)
            self.terminal_button.pack(side=tk.RIGHT, padx=5)
        elif mode == "api":
            self.api_frame.grid(row=7, column=0, columnspan=2, sticky=tk.W, padx=10, pady=5)
            self.terminal_button.pack_forget()
        else:
            self.ollama_frame.grid(row=8, column=0, columnspan=2, sticky=tk.W, padx=10, pady=5)
            self.terminal_button.pack_forget()
            self.refresh_ollama_models()

    def toggle_skip_pages(self):
        if self.skip_first_pages_var.get():
            self.skip_entry.configure(state='normal')
        else:
            self.skip_entry.configure(state='disabled')

    def toggle_custom_author(self):
        if self.use_custom_author_var.get():
            self.custom_author_entry.configure(state='normal')
        else:
            self.custom_author_entry.configure(state='disabled')

    def browse_file(self):
        file_path = filedialog.askopenfilename(
            title="Seleccionar Documento (PDF o Word)",
            filetypes=[
                ("Documentos (PDF / Word)", "*.pdf *.docx"),
                ("Archivos PDF", "*.pdf"),
                ("Documentos Word", "*.docx"),
            ]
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
            ]
        )
        if file_path:
            self.guide_file.set(file_path)
            self.do_guide_var.set(True)

    def login_antigravity(self):
        if os.name == 'nt':
            os.system('start cmd /k "agy --help"')
        else:
            self.msg_queue.put("Esta función abre la terminal solo en Windows.\n")

    def open_prompts_editor(self):
        editor = ctk.CTkToplevel(self.root)
        editor.title("Editar Perfiles y Prompts (.docx / .md / .txt)")
        editor.geometry("800x640")
        editor.attributes("-topmost", True)
        
        try:
            from corrector import load_prompts, read_prompt_file, save_prompt_file
            prompts = load_prompts(doc_type=self.get_doc_type_key())
            if len(prompts) == 2:
                system_personality, guide_prompt = prompts
            elif len(prompts) == 3:
                system_personality, _, guide_prompt = prompts
            else:
                system_personality = prompts[0]
                guide_prompt = ""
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
                ]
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
                ]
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

        # Perfil Activo (.docx / .md / .txt)
        header_frame_0 = ctk.CTkFrame(tab_profile, fg_color="transparent")
        header_frame_0.pack(fill=tk.X, pady=(5, 5))
        lbl_prof = f"Perfil activo: {os.path.basename(active_profile_path)}" if active_profile_path else "Perfil activo (ningún archivo seleccionado):"
        ctk.CTkLabel(header_frame_0, text=lbl_prof, font=ctk.CTkFont(weight="bold")).pack(side=tk.LEFT)
        buttons_0 = ctk.CTkFrame(header_frame_0, fg_color="transparent")
        buttons_0.pack(side=tk.RIGHT)
        ctk.CTkButton(buttons_0, text="Abrir (.docx/.md/.txt)", width=145, command=lambda: load_prompt_to_widget(profile_text)).pack(side=tk.LEFT, padx=(0,5))
        def _save_profile_as():
            saved = save_widget_to_prompt(profile_text, default_path=active_profile_path)
            if saved:
                self._select_profile_path(saved)
        ctk.CTkButton(buttons_0, text="Guardar como...", width=120, command=_save_profile_as).pack(side=tk.LEFT)

        profile_text = ctk.CTkTextbox(tab_profile, wrap=tk.WORD, font=("Consolas", 12))
        profile_text.pack(fill=tk.BOTH, expand=True, pady=(0, 5))
        profile_text.insert(tk.END, active_profile_text)

        # Corrector Prompt
        header_frame_1 = ctk.CTkFrame(tab_spelling, fg_color="transparent")
        header_frame_1.pack(fill=tk.X, pady=(5, 5))
        ctk.CTkLabel(header_frame_1, text="Personalidad del Corrector Ortográfico:", font=ctk.CTkFont(weight="bold")).pack(side=tk.LEFT)
        buttons_1 = ctk.CTkFrame(header_frame_1, fg_color="transparent")
        buttons_1.pack(side=tk.RIGHT)
        ctk.CTkButton(buttons_1, text="Abrir (.docx/.md/.txt)", width=145, command=lambda: load_prompt_to_widget(system_text)).pack(side=tk.LEFT, padx=(0,5))
        ctk.CTkButton(buttons_1, text="Guardar (.docx/.md/.txt)", width=155, command=lambda: save_widget_to_prompt(system_text)).pack(side=tk.LEFT)
        
        system_text = ctk.CTkTextbox(tab_spelling, wrap=tk.WORD, font=("Consolas", 12))
        system_text.pack(fill=tk.BOTH, expand=True, pady=(0, 5))
        system_text.insert(tk.END, system_personality)
        
        # Guide Prompt
        header_frame_3 = ctk.CTkFrame(tab_guide, fg_color="transparent")
        header_frame_3.pack(fill=tk.X, pady=(5, 5))
        ctk.CTkLabel(header_frame_3, text="Prompt para Guía / Rúbrica / Cuestionario (TXT):", font=ctk.CTkFont(weight="bold")).pack(side=tk.LEFT)
        buttons_3 = ctk.CTkFrame(header_frame_3, fg_color="transparent")
        buttons_3.pack(side=tk.RIGHT)
        ctk.CTkButton(buttons_3, text="Abrir (.docx/.md/.txt)", width=145, command=lambda: load_prompt_to_widget(guide_text)).pack(side=tk.LEFT, padx=(0,5))
        ctk.CTkButton(buttons_3, text="Guardar (.docx/.md/.txt)", width=155, command=lambda: save_widget_to_prompt(guide_text)).pack(side=tk.LEFT)
        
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
                prompts_file = os.path.join(base_dir, "prompts.json")
                with open(prompts_file, "w", encoding="utf-8") as f:
                    json.dump(prompts_data, f, indent=4, ensure_ascii=False)
                if active_profile_path and new_profile_content and save_prompt_file:
                    save_prompt_file(active_profile_path, new_profile_content)
                messagebox.showinfo("Guardado", "Los perfiles y prompts han sido guardados exitosamente.", parent=editor)
                editor.destroy()
            except Exception as e:
                messagebox.showerror("Error", f"No se pudieron guardar los perfiles:\n{e}", parent=editor)
                
        btn_frame = ctk.CTkFrame(main_frame, fg_color="transparent")
        btn_frame.pack(fill=tk.X, pady=10)
        
        ctk.CTkButton(btn_frame, text="Guardar", command=save_prompts, font=ctk.CTkFont(weight="bold")).pack(side=tk.RIGHT, padx=5)
        ctk.CTkButton(btn_frame, text="Cancelar", command=editor.destroy, fg_color="gray30", hover_color="gray20").pack(side=tk.RIGHT, padx=5)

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

    def run_correction_thread(self, input_path, output_path, num_agents, agent_name, mode, api_llm, api_model, do_spelling, do_methodology, do_guide, guide_path, cli_model="", skip_first_pages=0, doc_type="estadia", comment_author="Quirón", ollama_url="http://localhost:11434", ollama_model="", use_guide_agents=False, profile_path="", style_path=""):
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
            
        num_agents = self.agents_var.get()
        if num_agents < 1:
            messagebox.showwarning("Atención", "El número de agentes debe ser mayor a 0.")
            return
            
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
                messagebox.showwarning("Atención", "Por favor, ingresa la API Key para continuar.")
                return
                
            # Establecer variable de entorno
            if api_llm == "ChatGPT":
                os.environ["OPENAI_API_KEY"] = api_key
            elif api_llm == "Gemini":
                os.environ["GEMINI_API_KEY"] = api_key
            elif api_llm == "Claude":
                os.environ["ANTHROPIC_API_KEY"] = api_key
            elif api_llm == "Grok":
                os.environ["XAI_API_KEY"] = api_key
        elif mode == "ollama":
            if not ollama_model:
                messagebox.showwarning("Atención", "Por favor, ingresa o selecciona un modelo de Ollama.")
                return
        else:
            agent_name = self.agent_var.get()
            cli_model = self.cli_model_var.get()
            
        self.save_config()
            
        # Determinar archivo de salida
        if self.overwrite_var.get():
            output_path = input_path
        else:
            base, ext = os.path.splitext(input_path)
            output_path = f"{base}_corregido{ext}"
            
        self.console_text.configure(state=tk.NORMAL)
        self.console_text.delete(1.0, tk.END)
        self.console_text.configure(state=tk.DISABLED)
        self.update_gui_progress(0, 0)
        
        self.stop_event.clear()
        self.run_button.configure(state=tk.DISABLED)
        self.stop_button.configure(state=tk.NORMAL)
        if mode == "api":
            self.msg_queue.put(f"Iniciando proceso con {num_agents} hilos usando API de {api_llm} ({api_model})...\n")
        elif mode == "ollama":
            self.msg_queue.put(f"Iniciando proceso local (Ollama: {ollama_model} en {ollama_url})...\n")
        else:
            self.msg_queue.put(f"Iniciando proceso con {num_agents} agentes de {agent_name}...\n")
            
        self.msg_queue.put(f"Archivo entrada: {input_path}\n")
        self.msg_queue.put(f"Archivo salida: {output_path}\n")
        
        guide_path = self.guide_file.get()
        do_spelling = self.do_spelling_var.get()
        do_methodology = self.do_methodology_var.get()
        do_guide = self.do_guide_var.get()
        doc_type = self.get_doc_type_key()
        profile_path = self.profile_path_var.get().strip()
        style_path = self.style_path_var.get().strip()
        comment_author = self.comment_author_var.get().strip() if self.use_custom_author_var.get() else "Quirón"
        self.msg_queue.put(f"Perfil de revisión: {self.profile_label_var.get()} ({os.path.basename(profile_path) if profile_path else 'predeterminado'})\n")
        if style_path:
            self.msg_queue.put(f"Estilo de escritura: {self.style_label_var.get()} ({os.path.basename(style_path)})\n")
        self.msg_queue.put(f"Autor en comentarios: {comment_author if comment_author else '(sin nombre)'}\n")
        
        skip_first_pages = 0
        if self.skip_first_pages_var.get():
            try:
                skip_first_pages = max(0, int(self.num_skip_pages_var.get().strip()))
            except ValueError:
                skip_first_pages = 0
        
        if skip_first_pages > 0:
            self.msg_queue.put(f"Omitiendo las primeras {skip_first_pages} páginas (desde la 1 hasta la {skip_first_pages})...\n")

        if not do_spelling and not do_methodology and not do_guide:
            self.msg_queue.put("No se seleccionó ninguna tarea a realizar.\n")
            self.run_button.configure(state=tk.NORMAL)
            self.stop_button.configure(state=tk.DISABLED)
            return
            
        if do_guide and not guide_path:
            self.msg_queue.put("AVISO: Tarea de Evaluación con Guía ignorada por no seleccionar archivo de Guía/Rúbrica.\n")
            do_guide = False

        if not do_spelling and not do_methodology and not do_guide:
            self.run_button.configure(state=tk.NORMAL)
            self.stop_button.configure(state=tk.DISABLED)
            return
            
        use_guide_agents = self.use_guide_agents_var.get()
        if use_guide_agents and do_guide:
            self.msg_queue.put("Orquestador dinámico de guía activado (Planificador -> Especialistas -> Consolidador).\n")

        # Lanzar el hilo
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
        )
        thread.daemon = True
        thread.start()

if __name__ == "__main__":
    ctk.set_appearance_mode("System")
    ctk.set_default_color_theme("blue")
    root = ctk.CTk()
    app = QuironGUI(root)
    root.mainloop()
