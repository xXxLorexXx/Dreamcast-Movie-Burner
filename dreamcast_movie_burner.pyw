"""Dreamcast Movie Burner 3

Elige una película, se convierte a un formato que la Dreamcast puede reproducir
(MPEG-1 con nuestro reproductor DC Movie Player, o Sofdec con SFD_Player) y se graba en uno o varios CD-R que arrancan solos y la reproducen.

Novedad de la versión 2: opción para meter la película entera en un solo CD,
dure lo que dure, bajando la calidad de vídeo y de audio lo necesario.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import sys
import threading
import traceback
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dc_engine as eng  # noqa: E402

APP_TITLE = "Dreamcast Movie Burner 3"
CONFIG_PATH = eng.BASE_DIR / "config.json"
VIDEO_TYPES = [("Vídeos", "*.mkv *.mp4 *.avi *.mov *.m4v *.wmv *.mpg *.mpeg *.ts *.m2ts "
                          "*.webm *.flv *.vob *.ogv *.3gp *.divx *.xvid"),
               ("Todos los archivos", "*.*")]
SUB_TYPES = [("Subtítulos", "*.srt *.ass *.ssa *.vtt"), ("Todos los archivos", "*.*")]

PREVIEW_LENGTHS = ["3 min", "5 min", "10 min"]

NO_SUBS = "Ninguno"
EXT_SUBS = "Archivo externo…"


def safe_name(name: str) -> str:
    cleaned = "".join("_" if c in '<>:"/\\|?*' else c for c in name).strip(" .")
    return cleaned or "pelicula"


def unique_dir(path: Path) -> Path:
    if not path.exists():
        return path
    k = 2
    while (path.parent / f"{path.name} ({k})").exists():
        k += 1
    return path.parent / f"{path.name} ({k})"


def write_readme(movie_dir: Path, opts, n: int, loose: bool, plan=None):
    movie_dir.mkdir(parents=True, exist_ok=True)
    txt = [f"{opts.out_name} — preparado para Sega Dreamcast", "",
           f"Discos: {n}", ""]
    if plan is not None and plan.fit:
        txt += ["Ajustada para caber en un solo CD:", "  " + plan.describe(), ""]
    txt += [
           "Cada archivo .cdi es un CD-R autoarrancable (método data/data).",
           "- Grábalo con Dreamcast Movie Burner («Grabar un .cdi existente…») o con DiscJuggler.",
           "- También sirve para emuladores (Flycast, Redream) y para GDEMU/MODE.",
           "- La consola debe ser revisión 0 o 1 para arrancar CD-R.", ""]
    own = eng.is_own_player(getattr(opts, "player", eng.PLAYERS[0]))
    if own:
        txt += ["Reproductor: DC Movie Player (con menú). Mandos en la consola:",
                "  A ........... mostrar / ocultar el menú (botones, barra de progreso)",
                "  START ....... pausa / seguir",
                "  L / R ....... retroceder / avanzar 10 segundos (mantener = seguir saltando)",
                "  Cruceta ←/→ . (sin menú) retroceder / avanzar 1 minuto",
                "  X ........... ajustes: pantalla 4:3 o 16:9, ajustar / zoom / estirar, margen,",
                "                60 Hz o 50 Hz (con cable RGB o compuesto), volumen",
                "  Y ........... información técnica (fps, fotogramas perdidos, CPU)",
                "  B ........... cerrar el menú",
                "Si hay una VMU, guarda los ajustes y el punto donde pausaste (al volver a meter",
                "el disco pregunta si quieres continuar).", ""]
    if loose:
        txt += ["La carpeta «archivos del disco» contiene el contenido del CD:"]
        if own:
            txt += ["  1ST_READ.BIN = reproductor DC Movie Player",
                    "  MOVIE.MPG    = la película (MPEG-1 + MP2)",
                    "  MOVIE.IDX    = índice para avanzar y retroceder",
                    "  DCMP.INI     = título, proporción de la imagen y ajustes iniciales"]
        else:
            txt += ["  1ST_READ.BIN, MOVIE.BIN… = reproductor SFD_Player",
                    "  movie/BUMPER.SFD          = la película en formato Sofdec"]
        txt += ["  IP.BIN       = sector de arranque (para crear la imagen con otros programas)", ""]
    (movie_dir / "LEEME.txt").write_text("\n".join(txt), encoding="utf-8")


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict):
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def work_area(root: tk.Misc) -> tuple[int, int, int, int]:
    """Área útil del monitor (sin la barra de tareas) en píxeles reales."""
    try:
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:  # noqa: BLE001
        pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight() - 48


class ScrollFrame(ttk.Frame):
    """Marco con barra de desplazamiento vertical que solo aparece si hace falta."""

    def __init__(self, parent, **kw):
        super().__init__(parent, **kw)
        bg = ttk.Style().lookup("TFrame", "background") or "SystemButtonFace"
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, background=bg)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = ttk.Frame(self.canvas, padding=(0, 0, 12, 0))
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._update)
        self.canvas.bind("<Configure>", self._update)
        self.bind_all("<MouseWheel>", self._on_wheel, add="+")

    def _update(self, _e=None):
        self.canvas.itemconfigure(self._win, width=self.canvas.winfo_width())
        self.canvas.configure(scrollregion=(0, 0, self.inner.winfo_reqwidth(),
                                            self.inner.winfo_reqheight()))
        if self.inner.winfo_reqheight() > self.canvas.winfo_height() + 1:
            if not self.vsb.winfo_ismapped():
                self.vsb.pack(side="right", fill="y")
        else:
            if self.vsb.winfo_ismapped():
                self.vsb.pack_forget()
            self.canvas.yview_moveto(0)

    def _on_wheel(self, e):
        if not self.vsb.winfo_ismapped():
            return
        w = e.widget
        # Solo si el ratón está sobre esta zona (no sobre el registro u otra ventana)
        try:
            inside = str(w).startswith(str(self))
        except Exception:  # noqa: BLE001
            inside = False
        if inside:
            self.canvas.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), "units")


class App:
    def __init__(self, root: tk.Tk, initial: str | None):
        self.root = root
        self.cfg = load_config()
        self.q: queue.Queue = queue.Queue()
        self.media: eng.MediaInfo | None = None
        self.sub_file: Path | None = None
        self.burners: list[eng.Burner] = []
        self.runner: eng.Runner | None = None
        self.busy = False

        root.title(APP_TITLE)
        try:
            root.iconbitmap(str(eng.BASE_DIR / "icono.ico"))
        except tk.TclError:
            pass
        try:
            root.call("tk", "scaling", root.winfo_fpixels("1i") / 72)
        except tk.TclError:
            pass
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Title.TLabel", font=("Segoe UI", 16, "bold"), foreground="#e8590c")
        style.configure("Sub.TLabel", foreground="#555")
        style.configure("Plan.TLabel", font=("Segoe UI", 10, "bold"))
        style.configure("Big.TButton", font=("Segoe UI", 11, "bold"), padding=8)

        # La rueda del ratón desplaza la ventana, no cambia el valor de las listas
        for cls in ("TCombobox", "TSpinbox"):
            root.unbind_class(cls, "<MouseWheel>")
        self._build_ui()
        self._fit_to_screen()
        self.root.after(100, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        if eng.missing_tools():
            self.root.after(300, self._offer_tool_download)
        else:
            self.root.after(300, self.refresh_burners)
        if initial:
            self.root.after(400, lambda: self.load_movie(Path(initial)))

    # ------------------------------------------------------------------ UI --
    def _build_ui(self):
        """Ventana adaptable: cabecera arriba, botones y progreso fijos abajo y,
        en medio, las opciones dentro de una zona con barra de desplazamiento."""
        pad = dict(padx=10, pady=4)

        # Cabecera (fija)
        header = ttk.Frame(self.root, padding=(12, 10, 12, 4))
        header.pack(side="top", fill="x")
        self._header = header
        ttk.Label(header, text=APP_TITLE, style="Title.TLabel").pack(anchor="w")
        ttk.Label(header, text="Convierte una película y la graba en CD-R autoarrancable para Dreamcast",
                  style="Sub.TLabel").pack(anchor="w")

        # Pie (fijo): se empaqueta ANTES que el cuerpo para que nunca quede tapado
        footer = ttk.Frame(self.root, padding=(12, 4, 12, 10))
        footer.pack(side="bottom", fill="x")
        self._footer = footer
        ttk.Separator(self.root, orient="horizontal").pack(side="bottom", fill="x")

        # Cuerpo con scroll
        body = ScrollFrame(self.root)
        body.pack(side="top", fill="both", expand=True, padx=(12, 0))
        main = body.inner
        self._body = body
        self._wrap_labels: list[ttk.Label] = []

        # 1. Película
        f1 = ttk.LabelFrame(main, text=" 1. Película ", padding=8)
        f1.pack(fill="x", pady=4)
        row = ttk.Frame(f1)
        row.pack(fill="x")
        self.path_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.path_var, state="readonly").pack(side="left", fill="x", expand=True)
        self.btn_pick = ttk.Button(row, text="Elegir película…", command=self.pick_movie)
        self.btn_pick.pack(side="left", padx=(6, 0))
        self.info_var = tk.StringVar(value="Elige un archivo de vídeo (MKV, MP4, AVI…).")
        info_lbl = ttk.Label(f1, textvariable=self.info_var, style="Sub.TLabel")
        info_lbl.pack(anchor="w", pady=(4, 0))
        self._wrap_labels.append(info_lbl)

        # 2. Opciones
        f2 = ttk.LabelFrame(main, text=" 2. Opciones de conversión ", padding=8)
        f2.pack(fill="x", pady=4)
        f2.columnconfigure(1, weight=1)

        ttk.Label(f2, text="Audio:").grid(row=0, column=0, sticky="w", **pad)
        self.audio_cb = ttk.Combobox(f2, state="readonly")
        self.audio_cb.grid(row=0, column=1, sticky="ew", **pad)

        ttk.Label(f2, text="Subtítulos:").grid(row=1, column=0, sticky="w", **pad)
        self.subs_cb = ttk.Combobox(f2, state="readonly", values=[NO_SUBS, EXT_SUBS])
        self.subs_cb.set(NO_SUBS)
        self.subs_cb.grid(row=1, column=1, sticky="ew", **pad)
        self.subs_cb.bind("<<ComboboxSelected>>", self._on_subs)

        ttk.Label(f2, text="Reproductor:").grid(row=2, column=0, sticky="w", **pad)
        self.player_cb = ttk.Combobox(f2, state="readonly", values=eng.PLAYERS)
        self.player_cb.set(self.cfg.get("player", eng.PLAYERS[0])
                           if self.cfg.get("player") in eng.PLAYERS else eng.PLAYERS[0])
        self.player_cb.grid(row=2, column=1, sticky="ew", **pad)
        self.player_cb.bind("<<ComboboxSelected>>", lambda e: self._on_player())
        self.player_hint = tk.StringVar()
        hint_lbl = ttk.Label(f2, textvariable=self.player_hint, style="Sub.TLabel", wraplength=640)
        hint_lbl.grid(row=3, column=1, sticky="w", padx=10, pady=(0, 4))
        self._wrap_labels.append(hint_lbl)

        ttk.Label(f2, text="Imagen:").grid(row=4, column=0, sticky="w", **pad)
        self.image_cb = ttk.Combobox(f2, state="readonly", values=eng.IMAGE_MODES)
        self.image_cb.set(self.cfg.get("image_mode", eng.IMAGE_MODES[0]))
        self.image_cb.grid(row=4, column=1, sticky="ew", **pad)
        self.margin_var = tk.BooleanVar(value=self.cfg.get("tv_margin", True))
        ttk.Checkbutton(f2, text="Margen para tele de tubo (no se corta nada)",
                        variable=self.margin_var) \
            .grid(row=5, column=1, sticky="w", padx=10, pady=(0, 4))

        ttk.Label(f2, text="Tipo de CD-R:").grid(row=6, column=0, sticky="w", **pad)
        self.cd_cb = ttk.Combobox(f2, state="readonly", values=list(eng.CD_TYPES))
        self.cd_cb.set(self.cfg.get("cd_type", list(eng.CD_TYPES)[0]))
        self.cd_cb.grid(row=6, column=1, sticky="ew", **pad)
        self.cd_cb.bind("<<ComboboxSelected>>", lambda e: self._auto_discs())

        ttk.Label(f2, text="Número de discos:").grid(row=7, column=0, sticky="w", **pad)
        drow = ttk.Frame(f2)
        drow.grid(row=7, column=1, sticky="ew", **pad)
        self.discs_var = tk.IntVar(value=1)
        self.discs_sb = ttk.Spinbox(drow, from_=1, to=12, width=5, textvariable=self.discs_var,
                                    command=self._update_plan, state="readonly")
        self.discs_sb.pack(side="left")
        self.btn_rec = ttk.Button(drow, text="Recomendado", command=self._auto_discs)
        self.btn_rec.pack(side="left", padx=6)
        ttk.Label(drow, text="(más discos = mejor calidad)", style="Sub.TLabel").pack(side="left")

        self.fit_var = tk.BooleanVar(value=self.cfg.get("fit_one_cd", False))
        ttk.Checkbutton(f2, text="Meter la película entera en un solo CD "
                                 "(baja la calidad si hace falta)",
                        variable=self.fit_var, command=self._on_fit_toggle) \
            .grid(row=8, column=0, columnspan=2, sticky="w", padx=10, pady=(4, 0))
        self.plan_var = tk.StringVar(value="—")
        plan_lbl = ttk.Label(f2, textvariable=self.plan_var, style="Plan.TLabel", wraplength=640)
        plan_lbl.grid(row=9, column=0, columnspan=2, sticky="w", padx=10, pady=(2, 4))
        self._wrap_labels.append(plan_lbl)

        ttk.Label(f2, text="Vista previa:").grid(row=10, column=0, sticky="w", **pad)
        prow = ttk.Frame(f2)
        prow.grid(row=10, column=1, sticky="ew", **pad)
        self.prev_len_cb = ttk.Combobox(prow, state="readonly", width=8, values=PREVIEW_LENGTHS)
        self.prev_len_cb.set(self.cfg.get("preview_len", PREVIEW_LENGTHS[0]))
        self.prev_len_cb.pack(side="left")
        ttk.Label(prow, text="desde el minuto").pack(side="left", padx=(8, 4))
        self.prev_start_var = tk.IntVar(value=0)
        self.prev_start_sb = ttk.Spinbox(prow, from_=0, to=999, width=5,
                                         textvariable=self.prev_start_var)
        self.prev_start_sb.pack(side="left")
        self.btn_preview = ttk.Button(prow, text="Crear vista previa", command=self.start_preview,
                                      state="disabled")
        self.btn_preview.pack(side="left", padx=(10, 0))
        prev_lbl = ttk.Label(f2, text="Convierte solo ese trozo con los ajustes de arriba para ver cómo "
                                      "quedará (se abre en el PC y además deja un .cdi para Flycast).",
                             style="Sub.TLabel", wraplength=640)
        prev_lbl.grid(row=11, column=0, columnspan=2, sticky="w", padx=10)
        self._on_player(update=False)
        self._wrap_labels.append(prev_lbl)

        # 3. Salida
        f3 = ttk.LabelFrame(main, text=" 3. ¿Qué quieres hacer? ", padding=8)
        f3.pack(fill="x", pady=4)
        f3.columnconfigure(1, weight=1)
        self.burn_var = tk.BooleanVar(value=self.cfg.get("burn", True))
        mrow = ttk.Frame(f3)
        mrow.grid(row=0, column=0, columnspan=3, sticky="w", padx=10)
        ttk.Radiobutton(mrow, text="Convertir y grabar en CD-R", value=True,
                        variable=self.burn_var, command=self._on_burn_toggle).pack(side="left")
        ttk.Radiobutton(mrow, text="Solo crear la carpeta (sin grabar)", value=False,
                        variable=self.burn_var, command=self._on_burn_toggle).pack(side="left", padx=(16, 0))

        ttk.Label(f3, text="Grabadora:").grid(row=1, column=0, sticky="w", **pad)
        self.burner_cb = ttk.Combobox(f3, state="readonly")
        self.burner_cb.grid(row=1, column=1, sticky="ew", **pad)
        self.btn_scan = ttk.Button(f3, text="Buscar", command=self.refresh_burners)
        self.btn_scan.grid(row=1, column=2, **pad)

        ttk.Label(f3, text="Velocidad:").grid(row=2, column=0, sticky="w", **pad)
        self.speed_cb = ttk.Combobox(f3, state="readonly", values=list(eng.SPEEDS))
        self.speed_cb.set(self.cfg.get("speed", list(eng.SPEEDS)[0]))
        self.speed_cb.grid(row=2, column=1, sticky="ew", **pad)

        self.save_var = tk.BooleanVar(value=self.cfg.get("save_folder", False))
        self.save_chk = ttk.Checkbutton(f3, text="Guardar también la carpeta después de grabar",
                                        variable=self.save_var)
        self.save_chk.grid(row=3, column=0, columnspan=3, sticky="w", padx=10, pady=(6, 0))
        self.files_var = tk.BooleanVar(value=self.cfg.get("loose_files", True))
        files_chk = ttk.Checkbutton(f3, text="Incluir también los archivos sueltos "
                                             "(película, reproductor e IP.BIN)", variable=self.files_var)
        files_chk.grid(row=4, column=0, columnspan=3, sticky="w", padx=10)
        ttk.Label(f3, text="Guardar en:").grid(row=5, column=0, sticky="w", **pad)
        orow = ttk.Frame(f3)
        orow.grid(row=5, column=1, columnspan=2, sticky="ew", padx=10, pady=(0, 6))
        self.out_var = tk.StringVar(value=self.cfg.get("out_dir", ""))
        ttk.Entry(orow, textvariable=self.out_var).pack(side="left", fill="x", expand=True)
        ttk.Button(orow, text="Carpeta…", command=self.pick_out).pack(side="left", padx=(6, 0))
        ttk.Frame(main, height=6).pack(fill="x")   # respiro al final del scroll

        # ---- Pie fijo: botones, progreso y registro plegable ----
        brow = ttk.Frame(footer)
        brow.pack(fill="x", pady=(2, 4))
        self.btn_go = ttk.Button(brow, text="Convertir y grabar", style="Big.TButton",
                                 command=self.start_job, state="disabled")
        self.btn_go.pack(side="left")
        self.btn_burn_cdi = ttk.Button(brow, text="Grabar un .cdi existente…",
                                       command=self.burn_existing)
        self.btn_burn_cdi.pack(side="left", padx=8)
        self.btn_cancel = ttk.Button(brow, text="Cancelar", command=self.cancel_job, state="disabled")
        self.btn_cancel.pack(side="right")

        self.prog = ttk.Progressbar(footer, maximum=1000)
        self.prog.pack(fill="x", pady=(2, 2))
        srow = ttk.Frame(footer)
        srow.pack(fill="x")
        self.status_var = tk.StringVar(value="Listo.")
        ttk.Label(srow, textvariable=self.status_var).pack(side="left", fill="x", expand=True)
        self.log_visible = tk.BooleanVar(value=self.cfg.get("show_log", False))
        self.btn_log = ttk.Button(srow, text="", width=16, command=self._toggle_log)
        self.btn_log.pack(side="right")

        self.log_frame = ttk.Frame(footer)
        self.log_box = ScrolledText(self.log_frame, height=7, font=("Consolas", 8), state="disabled",
                                    background="#1e1e1e", foreground="#d4d4d4")
        self.log_box.pack(fill="both", expand=True, pady=(6, 0))
        self._apply_log_visibility()

        # Las etiquetas largas se ajustan al ancho de la ventana
        def rewrap(_e=None):
            width = max(300, main.winfo_width() - 60)
            for lbl in self._wrap_labels:
                lbl.configure(wraplength=width)
        main.bind("<Configure>", rewrap, add="+")
        self._on_burn_toggle()
        self._on_fit_toggle()

    def _toggle_log(self):
        self.log_visible.set(not self.log_visible.get())
        self._apply_log_visibility()

    def _apply_log_visibility(self):
        if self.log_visible.get():
            self.log_frame.pack(fill="both", expand=False)
            self.btn_log.configure(text="Ocultar registro ▾")
        else:
            self.log_frame.pack_forget()
            self.btn_log.configure(text="Ver registro ▸")

    def _fit_to_screen(self):
        """Tamaño inicial según el área útil de la pantalla (sin la barra de tareas)."""
        self.root.update_idletasks()
        left, top, right, bottom = work_area(self.root)
        avail_w, avail_h = right - left, bottom - top
        scale = self.root.winfo_fpixels("1i") / 96
        want_w = min(int(860 * scale), avail_w - 20)
        need_h = (self._header.winfo_reqheight() + self._footer.winfo_reqheight()
                  + self._body.inner.winfo_reqheight() + 16)
        want_h = min(need_h, avail_h - 50)       # margen para la barra de título
        x = left + max(0, (avail_w - want_w) // 2)
        y = top + max(0, min(40, (avail_h - want_h) // 2))
        self.root.geometry(f"{want_w}x{want_h}+{x}+{y}")
        self.root.minsize(min(int(520 * scale), avail_w), min(int(380 * scale), avail_h - 50))

    # ------------------------------------------------------------- helpers --
    def log(self, text: str):
        self.q.put(("log", text))

    def set_progress(self, value: float, text: str):
        self.q.put(("progress", value, text))

    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self.log_box.configure(state="normal")
                    self.log_box.insert("end", msg[1] + "\n")
                    self.log_box.see("end")
                    self.log_box.configure(state="disabled")
                elif kind == "progress":
                    self.prog["value"] = max(0, min(1000, msg[1] * 1000))
                    self.status_var.set(msg[2])
                elif kind == "ask":
                    _, dlg, title, text, event, holder = msg
                    holder.append(dlg(title, text, parent=self.root))
                    event.set()
                elif kind == "call":
                    msg[1]()
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def ask(self, dlg, title: str, text: str):
        """Muestra un diálogo desde el hilo de trabajo y espera la respuesta."""
        event, holder = threading.Event(), []
        self.q.put(("ask", dlg, title, text, event, holder))
        while not event.wait(0.2):
            if self.runner and self.runner.cancel_event.is_set():
                raise eng.Cancelled()
        return holder[0]

    def ui(self, fn):
        self.q.put(("call", fn))

    def _set_busy(self, busy: bool):
        self.busy = busy
        state = "disabled" if busy else "normal"
        for w in (self.btn_pick, self.btn_burn_cdi, self.btn_scan):
            w.configure(state=state)
        self.btn_go.configure(state="disabled" if busy or not self.media else "normal")
        self.btn_preview.configure(state="disabled" if busy or not self.media else "normal")
        self.btn_cancel.configure(state="normal" if busy else "disabled")
        if not busy:
            self._update_plan()

    def _store_cfg(self):
        self.cfg.update(image_mode=self.image_cb.get(), cd_type=self.cd_cb.get(),
                        player=self.player_cb.get(),
                        burn=self.burn_var.get(), speed=self.speed_cb.get(),
                        save_folder=self.save_var.get(), loose_files=self.files_var.get(), show_log=self.log_visible.get(),
                        tv_margin=self.margin_var.get(), fit_one_cd=self.fit_var.get(),
                        preview_len=self.prev_len_cb.get(),
                        out_dir=self.out_var.get())
        if self.burner_cb.get():
            self.cfg["burner"] = self.burner_cb.get()
        save_config(self.cfg)

    # --------------------------------------------------------------- tools --
    def _offer_tool_download(self):
        missing = ", ".join(eng.missing_tools())
        if not messagebox.askyesno(
                APP_TITLE,
                "Faltan herramientas necesarias en la carpeta 'tools':\n"
                f"{missing}\n\n¿Descargarlas ahora desde GitHub (Video2DreamcastDisc 1.1.4, "
                "unos 113 MB)?", parent=self.root):
            return
        self._set_busy(True)

        def work():
            try:
                eng.download_tools(self.set_progress, self.log)
                self.ui(self.refresh_burners)
            except Exception as e:  # noqa: BLE001
                self.log(traceback.format_exc())
                self.ui(lambda: messagebox.showerror(APP_TITLE, f"No se pudo descargar:\n{e}"))
            finally:
                self.ui(lambda: self._set_busy(False))
        threading.Thread(target=work, daemon=True).start()

    def refresh_burners(self):
        self.status_var.set("Buscando grabadoras…")
        self.btn_scan.configure(state="disabled")

        def work():
            try:
                found = eng.scan_burners()
            except Exception as e:  # noqa: BLE001
                found = []
                self.log(f"Error buscando grabadoras: {e}")

            def done():
                self.burners = found
                names = [str(b) for b in found]
                self.burner_cb.configure(values=names)
                prev = self.cfg.get("burner")
                if prev in names:
                    self.burner_cb.set(prev)
                elif names:
                    self.burner_cb.set(names[0])
                else:
                    self.burner_cb.set("")
                self.status_var.set(f"{len(found)} grabadora(s) encontrada(s)." if found else
                                    "No se encontró ninguna grabadora. Conéctala y pulsa «Buscar».")
                if not self.busy:
                    self.btn_scan.configure(state="normal")
            self.ui(done)
        threading.Thread(target=work, daemon=True).start()

    def selected_burner(self) -> eng.Burner | None:
        name = self.burner_cb.get()
        return next((b for b in self.burners if str(b) == name), None)

    # --------------------------------------------------------------- movie --
    def pick_movie(self):
        initial = self.cfg.get("last_dir") or str(Path.home())
        path = filedialog.askopenfilename(parent=self.root, title="Elige la película",
                                          initialdir=initial, filetypes=VIDEO_TYPES)
        if path:
            self.load_movie(Path(path))

    def load_movie(self, path: Path):
        if not path.exists():
            messagebox.showerror(APP_TITLE, f"No existe el archivo:\n{path}")
            return
        try:
            info = eng.probe(path)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror(APP_TITLE, str(e))
            return
        self.media = info
        self.sub_file = None
        self.cfg["last_dir"] = str(path.parent)
        self.path_var.set(str(path))
        self.info_var.set(info.summary())
        audio_vals = [t.label for t in info.audio] or ["(sin audio)"]
        self.audio_cb.configure(values=audio_vals)
        self.audio_cb.current(0)
        self.subs_cb.configure(values=[NO_SUBS] + [t.label + (" [imagen]" if t.codec in eng.IMAGE_SUB_CODECS else "")
                                                   for t in info.subs] + [EXT_SUBS])
        self.subs_cb.set(NO_SUBS)
        # Subtítulos .srt con el mismo nombre junto a la película
        for ext in (".srt", ".es.srt", ".spa.srt", ".ass"):
            cand = path.with_name(path.stem + ext)
            if cand.exists():
                self._set_ext_subs(cand)
                break
        if not self.out_var.get():
            self.out_var.set(str(path.parent))
        total_min = int(info.duration // 60)
        self.prev_start_sb.configure(to=max(0, total_min))
        self.prev_start_var.set(max(0, total_min // 2 - 2))   # por defecto, mitad de la peli
        if self.fit_var.get():
            self.discs_var.set(1)
            self._update_plan()
        else:
            self._auto_discs()
        self.btn_go.configure(state="normal")
        self.btn_preview.configure(state="normal")

    def _set_ext_subs(self, path: Path):
        self.sub_file = path
        label = f"Archivo: {path.name}"
        vals = [v for v in self.subs_cb.cget("values") if not str(v).startswith("Archivo: ")]
        vals.insert(len(vals) - 1, label)
        self.subs_cb.configure(values=vals)
        self.subs_cb.set(label)

    def _on_subs(self, _evt=None):
        if self.subs_cb.get() == EXT_SUBS:
            path = filedialog.askopenfilename(parent=self.root, title="Elige los subtítulos",
                                              initialdir=self.cfg.get("last_dir"), filetypes=SUB_TYPES)
            if path:
                self._set_ext_subs(Path(path))
            else:
                self.subs_cb.set(NO_SUBS)

    def budget(self) -> int:
        return eng.CD_TYPES.get(self.cd_cb.get(), list(eng.CD_TYPES.values())[0])

    def _auto_discs(self):
        if not self.media:
            return
        if self.fit_var.get():
            self._update_plan()
            return
        n_min, n_rec = eng.disc_counts(self.media, self.budget(), self.player_cb.get())
        self.discs_sb.configure(from_=n_min, to=max(n_min, 12))
        self.discs_var.set(n_rec)
        self._update_plan()

    def current_plan(self) -> eng.Plan:
        """Plan según las opciones; lanza EngineError si no cabe en un CD."""
        return eng.make_plan(self.media, self.discs_var.get(), self.budget(), self.fit_var.get(),
                             self.player_cb.get())

    def _on_player(self, update: bool = True):
        if eng.is_own_player(self.player_cb.get()):
            self.player_hint.set("Menú con el botón A: pausa, avanzar y retroceder, formato 4:3/16:9, "
                                 "zoom, margen, volumen… La imagen y el margen de abajo son solo "
                                 "los valores iniciales: se cambian luego en la consola.")
        else:
            self.player_hint.set("El reproductor de Video2DreamcastDisc: arranca y reproduce, sin "
                                 "menú ni controles.")
        if update and self.media:
            self._auto_discs()

    def _update_plan(self):
        if not self.media:
            return
        try:
            plan = self.current_plan()
        except eng.EngineError as e:
            self.plan_var.set(str(e))
            if not self.busy:
                self.btn_go.configure(state="disabled")
            return
        text = plan.describe()
        if not plan.fit and plan.discs > 1:
            text += "\n(Si la quieres en un solo CD, marca la casilla de arriba.)"
        self.plan_var.set(text)
        if not self.busy:
            self.btn_go.configure(state="normal")

    def _on_fit_toggle(self):
        fit = self.fit_var.get()
        self.discs_sb.configure(state="disabled" if fit else "readonly")
        self.btn_rec.configure(state="disabled" if fit else "normal")
        if fit:
            self.discs_var.set(1)
        elif self.media:
            self._auto_discs()
            return
        self._update_plan()

    def _on_burn_toggle(self):
        burn = self.burn_var.get()
        self.btn_go.configure(text="Convertir y grabar" if burn else "Crear carpeta")
        state = "normal" if burn else "disabled"
        self.save_chk.configure(state=state)
        self.speed_cb.configure(state="readonly" if burn else "disabled")
        self.burner_cb.configure(state="readonly" if burn else "disabled")

    def pick_out(self):
        d = filedialog.askdirectory(parent=self.root, title="Carpeta donde guardar",
                                    initialdir=self.out_var.get() or None)
        if d:
            self.out_var.set(d)

    # ----------------------------------------------------------------- job --
    def _selected_tracks(self):
        audio = None
        if self.media.audio:
            audio = self.media.audio[self.audio_cb.current()].index
        sub_track, sub_file = None, None
        sel = self.subs_cb.get()
        if sel.startswith("Archivo: "):
            sub_file = self.sub_file
        elif sel not in (NO_SUBS, EXT_SUBS, ""):
            idx = self.subs_cb.current() - 1
            if 0 <= idx < len(self.media.subs):
                sub_track = self.media.subs[idx].index
        return audio, sub_track, sub_file

    def start_job(self):
        if not self.media or self.busy:
            return
        if eng.missing_tools():
            self._offer_tool_download()
            return
        burn = self.burn_var.get()
        burner = self.selected_burner()
        if burn and not burner:
            messagebox.showwarning(APP_TITLE, "No hay grabadora seleccionada.\n"
                                   "Conecta la grabadora y pulsa «Buscar», o elige "
                                   "«Solo crear la carpeta (sin grabar)».")
            return
        save = self.save_var.get() or not burn
        out_dir = Path(self.out_var.get()) if self.out_var.get() else self.media.path.parent
        if save:
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                messagebox.showerror(APP_TITLE, f"No se puede usar la carpeta de salida:\n{e}")
                return

        fit = self.fit_var.get()
        discs = 1 if fit else self.discs_var.get()
        try:
            plan = self.current_plan()
        except eng.EngineError as e:
            messagebox.showerror(APP_TITLE, str(e))
            return
        work_root = eng.ascii_work_root()
        work_root.mkdir(parents=True, exist_ok=True)
        need = plan.est_bytes * (discs + 2) + 2 * 1024 ** 3
        free = shutil.disk_usage(work_root).free
        if free < need:
            if not messagebox.askyesno(APP_TITLE, f"Puede que no haya espacio suficiente en {work_root.drive}\n"
                                       f"Libre: {free / 1024 ** 3:.1f} GB · Necesario aprox.: "
                                       f"{need / 1024 ** 3:.1f} GB\n\n¿Continuar igualmente?"):
                return

        audio, sub_track, sub_file = self._selected_tracks()
        opts = eng.JobOptions(media=self.media, discs=discs, budget_bytes=self.budget(),
                              image_mode=self.image_cb.get(), tv_margin=self.margin_var.get(),
                              audio_track=audio,
                              sub_track=sub_track, sub_file=sub_file,
                              out_name=self.media.path.stem, fit_one_cd=fit,
                              player=self.player_cb.get())
        speed = eng.SPEEDS.get(self.speed_cb.get(), 1)
        self._loose = self.files_var.get()
        self._store_cfg()
        self.runner = eng.Runner(self.log)
        self._set_busy(True)
        self.log(f"\n##### {self.media.path.name} #####\n{plan.describe()}")
        threading.Thread(target=self._job_thread,
                         args=(opts, burn, burner, speed, save, out_dir, work_root),
                         daemon=True).start()

    def _job_thread(self, opts, burn, burner, speed, save, out_dir, work_root):
        runner = self.runner
        n = opts.discs
        conv_share = 0.6 if burn else 1.0
        cdis: list[Path] = []
        saved: list[Path] = []
        burned = 0
        job_dir = work_root / "trabajo"
        try:
            shutil.rmtree(job_dir, ignore_errors=True)
            job_dir.mkdir(parents=True)
            sub_dir = job_dir / "subs"
            sub_dir.mkdir()

            def conv_progress(i):
                return lambda v, t: self.set_progress(conv_share * (i + v) / n, t)

            conv = eng.Converter(runner, opts, job_dir, conv_progress(0))
            self.set_progress(0, "Preparando…")
            subs_info = conv.prepare_subs(sub_dir)
            if subs_info and subs_info[0] == "image":
                self.log("Subtítulos de imagen: se superpondrán sobre el vídeo.")

            movie_dir = None
            if save:
                movie_dir = unique_dir(out_dir / f"{safe_name(opts.out_name)} (Dreamcast)")

            def store(i, cdi, files):
                """Mueve el disco i a la carpeta final."""
                disc_dir = movie_dir if n == 1 else movie_dir / f"Disco {i + 1} de {n}"
                disc_dir.mkdir(parents=True, exist_ok=True)
                suffix = f" - Disco {i + 1} de {n}" if n > 1 else ""
                dest = disc_dir / f"{safe_name(opts.out_name)}{suffix}.cdi"
                self.set_progress(conv_share * (i + 1) / n if not burn else 1.0, f"Guardando {dest.name}")
                shutil.move(str(cdi), str(dest))
                if files:
                    shutil.move(str(files), str(disc_dir / files.name))
                saved.append(dest)

            for i in range(n):
                conv.progress = conv_progress(i)
                cdi, files = conv.build_disc(i, subs_info, sub_dir,
                                             keep_files=save and self._loose)
                if burn:
                    cdis.append((cdi, files))
                else:
                    store(i, cdi, files)       # sin grabar: se guarda en cuanto está listo

            if movie_dir is not None:
                write_readme(movie_dir, opts, n, self._loose, conv.final_plan)

            if burn:
                for i, (cdi, _files) in enumerate(cdis):
                    label = f"Disco {i + 1} de {n}"
                    ok = self.ask(messagebox.askokcancel, APP_TITLE,
                                  f"{label}\n\nMete un CD-R virgen en la grabadora y pulsa Aceptar.\n"
                                  "(Cancelar = no grabar más discos)")
                    if not ok:
                        self.log("Grabación omitida por el usuario.")
                        break
                    prog = (lambda v, t, i=i: self.set_progress(
                        conv_share + (1 - conv_share) * (i + v) / n, t))
                    if self._burn_with_recovery(
                            lambda: eng.burn_cdi(runner, cdi, burner, speed, work_root, prog, label),
                            runner, burner, speed, work_root, prog, label):
                        burned += 1

                if save:
                    for i, (cdi, files) in enumerate(cdis):
                        store(i, cdi, files)

            lines = []
            if burn:
                lines.append(f"Discos grabados: {burned} de {n}.")
            if burned:
                lines.append("Mete el disco 1 en la Dreamcast: arrancará solo y reproducirá la película.")
            self.set_progress(1.0, "¡Terminado!")
            if movie_dir is not None and saved:
                lines.append(f"\nCarpeta creada:\n{movie_dir}\n\n¿Quieres abrirla?")
                self.ui(lambda: messagebox.askyesno(APP_TITLE, "\n".join(lines))
                        and os.startfile(movie_dir))
            else:
                self.ui(lambda: messagebox.showinfo(APP_TITLE, "\n".join(lines) or "Terminado."))
        except eng.Cancelled:
            self.log("Cancelado.")
            self.set_progress(0, "Cancelado.")
        except Exception as e:  # noqa: BLE001
            self.log(traceback.format_exc())
            self.set_progress(0, "Error.")
            self.ui(lambda e=e: messagebox.showerror(APP_TITLE, f"Ha ocurrido un error:\n\n{e}"))
        finally:
            shutil.rmtree(job_dir, ignore_errors=True)
            self.ui(lambda: self._set_busy(False))

    # ------------------------------------------------------------- preview --
    def start_preview(self):
        if not self.media or self.busy:
            return
        if eng.missing_tools():
            self._offer_tool_download()
            return
        try:
            plan = self.current_plan()
        except eng.EngineError as e:
            messagebox.showerror(APP_TITLE, str(e))
            return
        length = int(self.prev_len_cb.get().split()[0]) * 60
        try:
            start = max(0, int(self.prev_start_var.get())) * 60
        except (tk.TclError, ValueError):
            start = 0
        dur = self.media.duration
        if start >= dur - 5:
            start = max(0, int(dur - length))
        out_dir = Path(self.out_var.get()) if self.out_var.get() else self.media.path.parent
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror(APP_TITLE, f"No se puede usar la carpeta de salida:\n{e}")
            return
        audio, sub_track, sub_file = self._selected_tracks()
        opts = eng.JobOptions(media=self.media, discs=plan.discs, budget_bytes=self.budget(),
                              image_mode=self.image_cb.get(), tv_margin=self.margin_var.get(),
                              audio_track=audio, sub_track=sub_track, sub_file=sub_file,
                              out_name=self.media.path.stem, fit_one_cd=plan.fit,
                              player=self.player_cb.get())
        self._store_cfg()
        self.runner = eng.Runner(self.log)
        self._set_busy(True)
        mins = self.prev_len_cb.get()
        self.log(f"\n##### Vista previa de {mins} de {self.media.path.name} #####\n{plan.describe()}")
        threading.Thread(target=self._preview_thread,
                         args=(opts, plan, start, length, out_dir, mins), daemon=True).start()

    def _preview_thread(self, opts, plan, start, length, out_dir, mins):
        work_root = eng.ascii_work_root()
        job_dir = work_root / "trabajo_preview"
        try:
            shutil.rmtree(job_dir, ignore_errors=True)
            job_dir.mkdir(parents=True)
            sub_dir = job_dir / "subs"
            sub_dir.mkdir()
            conv = eng.Converter(self.runner, opts, job_dir, self.set_progress)
            self.set_progress(0, "Preparando vista previa…")
            subs_info = conv.prepare_subs(sub_dir)
            mp4, cdi = conv.build_preview(plan, start, length, subs_info, sub_dir)

            name = safe_name(opts.out_name)
            dest = unique_dir(out_dir / f"{name} - vista previa {mins} (Dreamcast)")
            dest.mkdir(parents=True)
            pc_file = dest / f"{name} - vista previa (para ver en el PC).mp4"
            dc_file = dest / f"{name} - vista previa.cdi"
            shutil.move(str(mp4), str(pc_file))
            shutil.move(str(cdi), str(dc_file))
            (dest / "LEEME.txt").write_text(
                "\n".join([f"Vista previa de {mins} de «{opts.out_name}» "
                           f"(desde el minuto {int(start // 60)})", "",
                           "Ajustes con los que se ha hecho (los mismos que tendrá la película):",
                           "  " + plan.describe(), "",
                           f"- {pc_file.name}: para verla en el PC. Muestra justo la parte de la",
                           "  imagen que se ve en la Dreamcast y el sonido tal como sonará.",
                           f"- {dc_file.name}: para probarla en Flycast o grabarla en un CD-R.", ""]),
                encoding="utf-8")
            self.set_progress(1.0, "Vista previa lista.")
            self.log(f"Vista previa creada en {dest}")
            try:
                os.startfile(pc_file)
            except OSError:
                pass
            self.ui(lambda: messagebox.askyesno(
                APP_TITLE, f"Vista previa lista. Se está abriendo en el PC.\n\n"
                           f"También tienes el .cdi para probarla en Flycast:\n{dest}\n\n"
                           "¿Abrir la carpeta?") and os.startfile(dest))
        except eng.Cancelled:
            self.log("Cancelado.")
            self.set_progress(0, "Cancelado.")
        except Exception as e:  # noqa: BLE001
            self.log(traceback.format_exc())
            self.set_progress(0, "Error.")
            self.ui(lambda e=e: messagebox.showerror(APP_TITLE, f"No se pudo crear la vista previa:\n\n{e}"))
        finally:
            shutil.rmtree(job_dir, ignore_errors=True)
            self.ui(lambda: self._set_busy(False))

    def _burn_with_recovery(self, burn_fn, runner, burner, speed, work_root, prog, label) -> bool:
        """Ejecuta una grabación (desde el hilo de trabajo) con reintentos.

        Si la película (sesión 1) ya quedó grabada y solo falló la sesión de
        arranque, ofrece terminar ese mismo CD en vez de tirarlo.
        """
        action = burn_fn
        while True:
            try:
                action()
                return True
            except eng.SessionTwoFailed as e:
                self.log(str(e))
                ans = self.ask(messagebox.askyesnocancel, APP_TITLE,
                               f"{label}: la película ya está grabada en el CD, pero falló el "
                               f"último paso (la sesión de arranque):\n\n{str(e)[:600]}\n\n"
                               "Sí = terminar ESTE MISMO CD (déjalo en la grabadora)\n"
                               "No = empezar de nuevo con otro CD-R virgen\n"
                               "Cancelar = dejarlo (podrás terminarlo luego con "
                               "«Grabar un .cdi existente…»)")
                if ans is None:
                    return False
                if ans:
                    action = lambda: eng.finish_disc(runner, burner, speed, work_root,  # noqa: E731
                                                     prog, label)
                else:
                    if not self.ask(messagebox.askokcancel, APP_TITLE,
                                    "Mete otro CD-R virgen en la grabadora y pulsa Aceptar."):
                        return False
                    action = burn_fn
            except eng.EngineError as e:
                self.log(str(e))
                if not self.ask(messagebox.askretrycancel, APP_TITLE,
                                f"Falló la grabación del {label}:\n\n{str(e)[:600]}\n\n"
                                "Si el CD llegó a grabarse a medias, mete otro CD-R virgen.\n"
                                "Pulsa Reintentar para volver a intentarlo."):
                    return False
                action = burn_fn

    def burn_existing(self):
        if self.busy:
            return
        if eng.missing_tools():
            self._offer_tool_download()
            return
        burner = self.selected_burner()
        if not burner:
            messagebox.showwarning(APP_TITLE, "No hay grabadora seleccionada. Conéctala y pulsa «Buscar».")
            return
        speed = eng.SPEEDS.get(self.speed_cb.get(), 1)
        work_root = eng.ascii_work_root()
        finish = False
        if eng.pending_unfinished_disc(work_root):
            ans = messagebox.askyesnocancel(
                APP_TITLE, "Hay un CD a medias: la película se grabó pero falta la sesión de "
                           "arranque, por eso la Dreamcast no lo reconoce.\n\n"
                           "Sí = terminar ese CD (mételo en la grabadora)\n"
                           "No = grabar otra imagen .cdi")
            if ans is None:
                return
            finish = ans
        if finish:
            if not messagebox.askokcancel(APP_TITLE, "Mete el CD a medias en la grabadora, "
                                                     "espera unos segundos y pulsa Aceptar."):
                return
            path = None
        else:
            path = filedialog.askopenfilename(parent=self.root, title="Elige la imagen .cdi",
                                              initialdir=self.out_var.get() or None,
                                              filetypes=[("Imagen DiscJuggler", "*.cdi")])
            if not path:
                return
            if not messagebox.askokcancel(APP_TITLE, "Mete un CD-R virgen en la grabadora y pulsa Aceptar."):
                return
        self._store_cfg()
        self.runner = eng.Runner(self.log)
        self._set_busy(True)
        runner = self.runner
        label = "CD a medias" if finish else Path(path).name

        def work():
            try:
                if finish:
                    first = lambda: eng.finish_disc(runner, burner, speed, work_root,  # noqa: E731
                                                    self.set_progress, label)
                else:
                    first = lambda: eng.burn_cdi(runner, Path(path), burner, speed,  # noqa: E731
                                                 work_root, self.set_progress, label)
                if self._burn_with_recovery(first, runner, burner, speed, work_root,
                                            self.set_progress, label):
                    self.ui(lambda: messagebox.showinfo(APP_TITLE, "Disco grabado correctamente."))
                else:
                    self.set_progress(0, "Grabación no completada.")
            except eng.Cancelled:
                self.set_progress(0, "Cancelado.")
            except Exception as e:  # noqa: BLE001
                self.log(traceback.format_exc())
                self.set_progress(0, "Error.")
                self.ui(lambda e=e: messagebox.showerror(APP_TITLE, f"Falló la grabación:\n\n{e}"))
            finally:
                self.ui(lambda: self._set_busy(False))
        threading.Thread(target=work, daemon=True).start()

    def cancel_job(self):
        if not self.runner:
            return
        if "grabando" in self.status_var.get().lower():
            if not messagebox.askyesno(APP_TITLE, "Se está grabando un disco. Si cancelas, ese CD-R "
                                       "quedará inservible.\n\n¿Cancelar de todos modos?"):
                return
        self.runner.cancel()

    def _on_close(self):
        if self.busy:
            if not messagebox.askyesno(APP_TITLE, "Hay un trabajo en marcha. ¿Cancelarlo y salir?"):
                return
            if self.runner:
                self.runner.cancel()
        self._store_cfg()
        self.root.destroy()


def cli_create_folder(video: Path, out_dir: Path, fit: bool = False) -> int:
    """Modo sin ventana: «Dreamcast Movie Burner 3.exe --crear-carpeta video [carpeta] [--un-cd]».

    Crea la carpeta con los ajustes recomendados y deja un registro en ella.
    Con --un-cd mete toda la película en un solo CD.
    """
    log_lines: list[str] = []
    log = log_lines.append
    movie_dir = None
    try:
        info = eng.probe(video)
        budget = list(eng.CD_TYPES.values())[0]
        player = os.environ.get("DCMB_PLAYER", eng.PLAYERS[0])
        if player not in eng.PLAYERS:
            player = eng.PLAYERS[1] if "sfd" in player.lower() else eng.PLAYERS[0]
        n = 1 if fit else eng.disc_counts(info, budget, player)[1]
        log(eng.make_plan(info, n, budget, fit, player).describe())
        movie_dir = unique_dir(out_dir / f"{safe_name(video.stem)} (Dreamcast)")
        movie_dir.mkdir(parents=True)
        opts = eng.JobOptions(media=info, discs=n, budget_bytes=budget,
                              audio_track=info.audio[0].index if info.audio else None,
                              out_name=video.stem, fit_one_cd=fit, player=player)
        log(info.summary())
        job_dir = eng.ascii_work_root() / "trabajo_cli"
        shutil.rmtree(job_dir, ignore_errors=True)
        job_dir.mkdir(parents=True)
        conv = eng.Converter(eng.Runner(log), opts, job_dir, lambda v, t: None)
        for i in range(n):
            cdi, files = conv.build_disc(i, None, job_dir, keep_files=True)
            disc_dir = movie_dir if n == 1 else movie_dir / f"Disco {i + 1} de {n}"
            disc_dir.mkdir(parents=True, exist_ok=True)
            suffix = f" - Disco {i + 1} de {n}" if n > 1 else ""
            shutil.move(str(cdi), str(disc_dir / f"{safe_name(video.stem)}{suffix}.cdi"))
            shutil.move(str(files), str(disc_dir / files.name))
        write_readme(movie_dir, opts, n, True, conv.final_plan)
        shutil.rmtree(job_dir, ignore_errors=True)
        log("OK")
        code = 0
    except Exception:  # noqa: BLE001
        log(traceback.format_exc())
        code = 1
    target = movie_dir if movie_dir and movie_dir.exists() else out_dir
    (target / "registro_conversion.txt").write_text("\n".join(log_lines), encoding="utf-8")
    return code


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--crear-carpeta":
        args = [a for a in sys.argv[2:] if a != "--un-cd"]
        fit = "--un-cd" in sys.argv[2:]
        video = Path(args[0])
        out = Path(args[1]) if len(args) > 1 else video.parent
        sys.exit(cli_create_folder(video, out, fit))
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass
    root = tk.Tk()
    App(root, sys.argv[1] if len(sys.argv) > 1 else None)
    root.mainloop()


if __name__ == "__main__":
    main()
