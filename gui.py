"""
gui.py — Графический интерфейс для AI File Sorter (Tkinter, stdlib only).
"""
import os
import sys
import json
import hashlib
import shutil
import subprocess
import threading
import urllib.request
import traceback
from pathlib import Path


def find_project_root() -> Path:
    here = Path(__file__).resolve().parent
    for parent in [here, *here.parents]:
        if (parent / "pyproject.toml").exists() or (parent / "langgraph.json").exists():
            return parent
    return here


PROJECT_ROOT = find_project_root()
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DIRECTORY_AGENT_DIR = Path(
    os.getenv(
        "DIRECTORY_AGENT_PROMPTS_DIR",
        str(PROJECT_ROOT / "src" / "agent" / "directory_agent"),
    )
)


def _rollback_backup_path(directory: str) -> Path:
    h = hashlib.md5(os.path.abspath(directory).encode("utf-8")).hexdigest()[:12]
    return DIRECTORY_AGENT_DIR / "rollback" / f"{h}.json"


def _clear_empty_dirs(root: str) -> None:
    root_abs = os.path.abspath(root)
    for dirpath, _dirnames, _filenames in os.walk(root_abs, topdown=False):
        if os.path.abspath(dirpath) == root_abs:
            continue
        try:
            if not os.listdir(dirpath):
                os.rmdir(dirpath)
        except OSError:
            pass


# ════════════════════════════════════════════════════════════════════
#  WORKER MODE
# ════════════════════════════════════════════════════════════════════
def run_worker(directory: str, dry_run: bool) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    os.chdir(str(PROJECT_ROOT))
    directory = os.path.abspath(directory)
    prefs = os.environ.get("SORTER_USER_PREFERENCES", "").strip()

    try:
        import src.agent.graph as g_mod
        from src.agent.graph import graph

        if not getattr(g_mod, "AGENTS_LOADED", True):
            print(f"[FATAL] Агенты не загрузились: {g_mod.IMPORT_ERROR}", flush=True)
            return 1

        if prefs:
            print(f"[PREFS] Предпочтения: {prefs}", flush=True)

        if dry_run:
            print("[DRY-RUN] Файлы НЕ будут перемещены. Только расчёт путей.\n",
                  flush=True)

            def dry_call_directory_agent(combined_tags, target_dir, preferences=""):
                prompts_dir = g_mod.DIRECTORY_AGENT_PROMPTS_DIR
                tegs_path = os.path.join(prompts_dir, "tegs.json")
                folder_ctx = os.path.basename(os.path.normpath(target_dir))
                try:
                    os.makedirs(prompts_dir, exist_ok=True)
                    with open(tegs_path, "w", encoding="utf-8") as f:
                        json.dump(combined_tags, f, ensure_ascii=False, indent=2)
                    paths = g_mod.Teg_analyse(target_dir, preferences, folder_ctx)
                except Exception as e:
                    traceback.print_exc()
                    return {"moved": [], "errors": [{"error": str(e)}],
                            "total": 0, "error": str(e)}
                return {
                    "moved": [],
                    "would_move": [{"to": p} for p in paths],
                    "errors": [],
                    "total": len(paths),
                }

            g_mod.call_directory_agent = dry_call_directory_agent

        quoted = f'"{directory}"'
        print(f"Отправка в граф: Sort files in {quoted}", flush=True)
        result = graph.invoke(
            {"messages": [("user", f"Sort files in {quoted}")],
             "user_preferences": prefs},
            config={"recursion_limit": 100},
        )
        final = (result or {}).get("final_summary") or "(нет ответа)"
        print("\n=== ИТОГОВОЕ СООБЩЕНИЕ АГЕНТА ===", flush=True)
        print(final, flush=True)

        if dry_run:
            np_path = DIRECTORY_AGENT_DIR / "new_paths.json"
            if np_path.exists():
                try:
                    planned = json.loads(np_path.read_text(encoding="utf-8"))
                    print(f"\n=== ПЛАН ПЕРЕМЕЩЕНИЙ: {len(planned)} файлов ===",
                          flush=True)
                    for p in planned:
                        print(f"  {p}", flush=True)
                except Exception as e:
                    print(f"[WARN] Не удалось прочитать new_paths.json: {e}",
                          flush=True)

        return 0

    except Exception:
        print("\n=== ОШИБКА ВЫПОЛНЕНИЯ ===", flush=True)
        traceback.print_exc()
        return 1


def run_rollback_worker(directory: str) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    os.chdir(str(PROJECT_ROOT))
    directory = os.path.abspath(directory)
    bp = _rollback_backup_path(directory)

    if not bp.exists():
        print(f"[ROLLBACK] Backup не найден: {bp}", flush=True)
        return 1

    try:
        data = json.loads(bp.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[ROLLBACK] Не удалось прочитать backup: {e}", flush=True)
        return 1

    moved = data.get("moved", [])
    if not moved:
        print("[ROLLBACK] В backup нет перемещений.", flush=True)
        bp.unlink(missing_ok=True)
        return 0

    print(f"[ROLLBACK] Возвращаю {len(moved)} файлов в исходное место...", flush=True)
    errors = 0
    for item in reversed(moved):
        src = item.get("to")
        dst = item.get("from")
        if not src or not dst:
            continue
        if not os.path.exists(src):
            print(f"  [skip] нет файла: {src}", flush=True)
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst):
                base, ext = os.path.splitext(dst)
                n = 1
                while os.path.exists(f"{base}_rollback{n}{ext}"):
                    n += 1
                dst = f"{base}_rollback{n}{ext}"
            shutil.move(src, dst)
            print(f"  {src} → {dst}", flush=True)
        except Exception as e:
            print(f"  [err] {src}: {e}", flush=True)
            errors += 1

    _clear_empty_dirs(directory)
    bp.unlink(missing_ok=True)
    print(f"[ROLLBACK] Готово. Ошибок: {errors}", flush=True)
    return 0 if errors == 0 else 1


# ════════════════════════════════════════════════════════════════════
#  GUI
# ════════════════════════════════════════════════════════════════════
def run_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    from tkinter.scrolledtext import ScrolledText

    BG       = "#1e1e1e"
    PANEL    = "#252526"
    INPUT_BG = "#3c3c3c"
    FG       = "#d4d4d4"
    MUTED    = "#9d9d9d"
    ACCENT   = "#0e639c"
    ACCENT_H = "#1177bb"
    GREEN    = "#89d185"
    RED      = "#f48771"
    YELLOW   = "#cca700"
    BLUE     = "#75beff"
    BORDER   = "#3c3c3c"

    root = tk.Tk()
    root.title("AI File Sorter — Графический интерфейс")
    root.geometry("1120x820")
    root.minsize(860, 620)
    root.configure(bg=BG)

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass

    style.configure(".", background=BG, foreground=FG,
                    fieldbackground=INPUT_BG, bordercolor=BORDER)
    style.configure("TFrame", background=BG)
    style.configure("Panel.TFrame", background=PANEL)
    style.configure("TLabel", background=BG, foreground=FG)
    style.configure("Muted.TLabel", background=BG, foreground=MUTED)
    style.configure("Panel.TLabel", background=PANEL, foreground=FG)
    style.configure("Title.TLabel", background=BG, foreground=FG,
                    font=("Segoe UI", 15, "bold"))
    style.configure("TEntry", fieldbackground=INPUT_BG, foreground=FG,
                    insertcolor=FG, bordercolor=BORDER)
    style.configure("TButton", background="#333333", foreground=FG,
                    bordercolor=BORDER, focuscolor=BG, padding=(10, 6))
    style.map("TButton",
              background=[("active", "#444444"), ("disabled", "#2a2a2a")],
              foreground=[("disabled", "#777777")])
    style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                    font=("Segoe UI", 10, "bold"), padding=(14, 8))
    style.map("Accent.TButton",
              background=[("active", ACCENT_H), ("disabled", "#2a4a5e")],
              foreground=[("disabled", "#9bb0bc")])
    style.configure("Danger.TButton", background="#7a2e2e", foreground="#ffffff",
                    padding=(12, 6))
    style.map("Danger.TButton",
              background=[("active", "#a13c3c"), ("disabled", "#3a2222")])
    style.configure("TCheckbutton", background=BG, foreground=FG)
    style.map("TCheckbutton", background=[("active", BG)])
    style.configure("TRadiobutton", background=BG, foreground=FG)
    style.map("TRadiobutton", background=[("active", BG)])
    style.configure("TNotebook", background=BG, bordercolor=BORDER)
    style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED,
                    padding=(14, 7))
    style.map("TNotebook.Tab",
              background=[("selected", BG)],
              foreground=[("selected", FG)])
    style.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                    foreground=FG, rowheight=24, bordercolor=BORDER)
    style.configure("Treeview.Heading", background="#333333", foreground=FG,
                    relief="flat")
    style.map("Treeview", background=[("selected", ACCENT)])
    style.configure("Horizontal.TProgressbar", troughcolor=PANEL,
                    background=ACCENT, bordercolor=BORDER)

    state = {"proc": None, "running": False, "last_dir": ""}

    header = ttk.Frame(root, padding=(14, 12, 14, 4))
    header.pack(fill=tk.X)
    ttk.Label(header, text="🤖 AI File Sorter", style="Title.TLabel").pack(anchor=tk.W)
    ttk.Label(header,
              text="Локальная сортировка файлов: Text + Image + Code агенты → Directory Agent (Qwen 2.5:7B)",
              style="Muted.TLabel").pack(anchor=tk.W, pady=(2, 0))

    path_frame = ttk.Frame(root, padding=(14, 8, 14, 4))
    path_frame.pack(fill=tk.X)

    ttk.Label(path_frame, text="Папка:").pack(side=tk.LEFT)
    path_var = tk.StringVar()
    path_entry = ttk.Entry(path_frame, textvariable=path_var, font=("Consolas", 10))
    path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))

    def browse():
        p = filedialog.askdirectory(title="Выберите папку для сортировки")
        if p:
            path_var.set(p)

    def open_folder():
        p = path_var.get().strip()
        if not p or not os.path.isdir(p):
            return
        try:
            if sys.platform == "win32":
                os.startfile(p)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", p])
            else:
                subprocess.Popen(["xdg-open", p])
        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось открыть папку:\n{e}")

    ttk.Button(path_frame, text="Обзор…", command=browse).pack(side=tk.LEFT)
    open_btn = ttk.Button(path_frame, text="📂 Открыть", command=open_folder)
    open_btn.pack(side=tk.LEFT, padx=(6, 0))

    rollback_btn = ttk.Button(path_frame, text="↩ Откатить", state=tk.DISABLED)
    rollback_btn.pack(side=tk.LEFT, padx=(6, 0))

    def refresh_rollback_btn():
        p = path_var.get().strip()
        if p and os.path.isdir(p):
            bp = _rollback_backup_path(p)
            if bp.exists():
                rollback_btn.configure(state=tk.NORMAL)
                return
        rollback_btn.configure(state=tk.DISABLED)

    prefs_frame = ttk.Frame(root, padding=(14, 2, 14, 4))
    prefs_frame.pack(fill=tk.X)
    ttk.Label(prefs_frame,
              text="Предпочтения / инструкции (необязательно, но имеют приоритет):",
              style="Muted.TLabel").pack(anchor=tk.W)
    prefs_text = tk.Text(prefs_frame, height=3, bg=INPUT_BG, fg=FG,
                         insertbackground=FG, font=("Consolas", 10),
                         relief="flat", borderwidth=0, wrap=tk.WORD)
    prefs_text.pack(fill=tk.X, pady=(4, 0))

    summary_var = tk.StringVar(value="Выберите папку для анализа состава файлов")
    ttk.Label(root, textvariable=summary_var, style="Muted.TLabel",
              padding=(16, 2, 14, 4)).pack(anchor=tk.W)

    try:
        import src.agent.graph as _g
        AGENT_EXT = _g.AGENT_EXTENSIONS
    except Exception:
        AGENT_EXT = {
            "text_agent": {".txt", ".md", ".rtf", ".csv", ".tsv", ".json", ".xml",
                           ".yml", ".yaml", ".ini", ".cfg", ".conf", ".log", ".tex", ".rst"},
            "image_agent": {".raw", ".jpg", ".jpeg", ".jfif", ".png", ".tiff",
                            ".bmp", ".gif", ".webp"},
            "coding_agent": {".cpp", ".c", ".py"},
        }

    def refresh_summary(*_):
        refresh_rollback_btn()
        p = path_var.get().strip()
        if not p or not os.path.isdir(p):
            summary_var.set("Выберите папку для анализа состава файлов")
            return
        try:
            counts = {"text_agent": 0, "image_agent": 0, "coding_agent": 0, "other": 0}
            for entry in os.listdir(p):
                full = os.path.join(p, entry)
                if not os.path.isfile(full):
                    continue
                ext = os.path.splitext(entry)[1].lower()
                matched = False
                for ag, exts in AGENT_EXT.items():
                    if ext in exts:
                        counts[ag] += 1
                        matched = True
                        break
                if not matched:
                    counts["other"] += 1
            total = sum(counts.values())
            summary_var.set(
                f"Файлов на верхнем уровне: {total}  |  "
                f"Текст: {counts['text_agent']}  •  "
                f"Изображения: {counts['image_agent']}  •  "
                f"Код: {counts['coding_agent']}  •  "
                f"Прочие (игнор): {counts['other']}"
            )
        except Exception as e:
            summary_var.set(f"Ошибка чтения папки: {e}")

    path_var.trace_add("write", refresh_summary)

    ctrl = ttk.Frame(root, padding=(14, 4, 14, 6))
    ctrl.pack(fill=tk.X)

    mode_var = tk.StringVar(value="real")
    ttk.Radiobutton(ctrl, text="Реальная сортировка (перемещать файлы)",
                    variable=mode_var, value="real").pack(side=tk.LEFT)
    ttk.Radiobutton(ctrl, text="Предпросмотр (dry-run, без перемещения)",
                    variable=mode_var, value="dry").pack(side=tk.LEFT, padx=(14, 0))

    stop_btn = ttk.Button(ctrl, text="■ Стоп", style="Danger.TButton", state=tk.DISABLED)
    stop_btn.pack(side=tk.RIGHT)
    start_btn = ttk.Button(ctrl, text="▶  Запустить", style="Accent.TButton")
    start_btn.pack(side=tk.RIGHT, padx=(0, 8))

    prog_frame = ttk.Frame(root, padding=(14, 0, 14, 6))
    prog_frame.pack(fill=tk.X)
    progress = ttk.Progressbar(prog_frame, mode="indeterminate")
    progress.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
    status_var = tk.StringVar(value="Готов")
    ttk.Label(prog_frame, textvariable=status_var).pack(side=tk.LEFT)

    notebook = ttk.Notebook(root)
    notebook.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 10))

    log_tab = ttk.Frame(notebook)
    notebook.add(log_tab, text="Журнал выполнения")
    log_widget = ScrolledText(
        log_tab, bg="#1b1b1b", fg=FG, insertbackground=FG,
        font=("Consolas", 10), wrap=tk.WORD, state=tk.DISABLED,
        relief="flat", borderwidth=0,
    )
    log_widget.pack(fill=tk.BOTH, expand=True)
    log_widget.tag_configure("err", foreground=RED)
    log_widget.tag_configure("warn", foreground=YELLOW)
    log_widget.tag_configure("ok", foreground=GREEN)
    log_widget.tag_configure("head", foreground=BLUE, font=("Consolas", 10, "bold"))
    log_widget.tag_configure("muted", foreground=MUTED)

    plan_tab = ttk.Frame(notebook)
    notebook.add(plan_tab, text="План / new_paths.json")
    plan_toolbar = ttk.Frame(plan_tab, padding=6)
    plan_toolbar.pack(fill=tk.X)
    plan_count_var = tk.StringVar(value="Файлов в плане: 0")
    ttk.Label(plan_toolbar, textvariable=plan_count_var).pack(side=tk.LEFT)
    plan_path_label = ttk.Label(plan_toolbar, text="", style="Muted.TLabel")
    plan_path_label.pack(side=tk.LEFT, padx=(12, 0))

    def refresh_plan():
        tree.delete(*tree.get_children())
        np_path = DIRECTORY_AGENT_DIR / "new_paths.json"
        if not np_path.exists():
            plan_count_var.set("new_paths.json ещё не создан")
            plan_path_label.configure(text=str(np_path))
            return
        try:
            data = json.loads(np_path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                plan_count_var.set("new_paths.json: не массив")
                return
            plan_count_var.set(f"Файлов в плане: {len(data)}")
            plan_path_label.configure(text=str(np_path))
            for i, p in enumerate(data, 1):
                if not isinstance(p, str):
                    continue
                parts = p.split("/")
                folder = "/".join(parts[:-1])
                fname = parts[-1] if parts else p
                top = parts[0] if parts else ""
                tags = ("warn",) if top in ("Other", "Unsorted") else ()
                tree.insert("", tk.END, values=(i, folder, fname, p), tags=tags)
        except Exception as e:
            plan_count_var.set(f"Ошибка чтения плана: {e}")

    ttk.Button(plan_toolbar, text="🔄 Обновить", command=refresh_plan).pack(side=tk.RIGHT)

    tree_frame = ttk.Frame(plan_tab)
    tree_frame.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))
    cols = ("num", "folder", "file", "full")
    tree = ttk.Treeview(tree_frame, columns=cols, show="headings")
    tree.heading("num", text="#")
    tree.heading("folder", text="Папка (категория)")
    tree.heading("file", text="Файл")
    tree.heading("full", text="Полный путь")
    tree.column("num", width=45, anchor="center", stretch=False)
    tree.column("folder", width=280)
    tree.column("file", width=220)
    tree.column("full", width=420)
    vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=vsb.set)
    tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    vsb.pack(side=tk.RIGHT, fill=tk.Y)
    tree.tag_configure("warn", foreground=YELLOW)

    diag_tab = ttk.Frame(notebook, padding=12)
    notebook.add(diag_tab, text="Диагностика")
    diag_text = ScrolledText(
        diag_tab, bg="#1b1b1b", fg=FG, font=("Consolas", 10),
        wrap=tk.WORD, state=tk.DISABLED, relief="flat",
    )
    diag_text.pack(fill=tk.BOTH, expand=True)
    diag_text.tag_configure("err", foreground=RED)
    diag_text.tag_configure("ok", foreground=GREEN)
    diag_text.tag_configure("warn", foreground=YELLOW)
    diag_text.tag_configure("head", foreground=BLUE, font=("Consolas", 10, "bold"))

    def diag_write(text, tag=None):
        diag_text.configure(state=tk.NORMAL)
        diag_text.insert(tk.END, text + "\n", tag or ())
        diag_text.see(tk.END)
        diag_text.configure(state=tk.DISABLED)

    def run_diagnostics():
        diag_text.configure(state=tk.NORMAL)
        diag_text.delete("1.0", tk.END)
        diag_text.configure(state=tk.DISABLED)

        diag_write(f"Project root: {PROJECT_ROOT}", "head")
        diag_write(f"Directory agent dir: {DIRECTORY_AGENT_DIR}")
        diag_write(f"Python: {sys.executable}")
        diag_write("")

        required_prompts = [
            "teg_analyse_prompt.txt",
            "validate_paths_prompt.txt",
            "validate_tree_structure_prompt.txt",
            "validate_tree_files_prompt.txt",
        ]
        diag_write("=== Файлы промптов ===", "head")
        for fn in required_prompts:
            p = DIRECTORY_AGENT_DIR / fn
            diag_write(f"  {'✓' if p.exists() else '✗'} {fn}",
                       "ok" if p.exists() else "err")
        diag_write("")

        diag_write("=== Импорт src.agent.graph ===", "head")
        try:
            import src.agent.graph as g
            loaded = getattr(g, "AGENTS_LOADED", "?")
            diag_write(f"  AGENTS_LOADED = {loaded}", "ok" if loaded else "err")
            if getattr(g, "IMPORT_ERROR", None):
                diag_write(f"  IMPORT_ERROR = {g.IMPORT_ERROR!r}", "err")
            diag_write(f"  OLLAMA_MODEL = {getattr(g, 'OLLAMA_MODEL', '?')}")
            diag_write(f"  OLLAMA_BASE_URL = {getattr(g, 'OLLAMA_BASE_URL', '?')}")
        except Exception as e:
            diag_write(f"  Ошибка импорта: {e}", "err")
        diag_write("")

        diag_write("=== API агентов ===", "head")
        for label, modpath, names in [
            ("image_agent", "src.agent.image_agent.agent_graph",
             [("image_agent", "image_agent(files)"),
              ("process_folder", "process_folder(dir) [legacy]")]),
            ("text_agent", "src.agent.text_agent.text_agent",
             [("text_agent", "text_agent(files)"),
              ("process_text_folder", "process_text_folder(dir) [legacy]")]),
            ("code_agent", "src.agent.code_agent.code_agent",
             [("code_agent", "code_agent(files)")]),
            ("directory_agent", "src.agent.directory_agent.Teg_analyser",
             [("Teg_analyse", "Teg_analyse(directory, preferences, folder_context)")]),
        ]:
            try:
                mod = __import__(modpath, fromlist=["*"])
                found = [pretty for attr, pretty in names if hasattr(mod, attr)]
                if found:
                    diag_write(f"  ✓ {label}: {', '.join(found)}", "ok")
                else:
                    diag_write(f"  ✗ {label}: не найдено ни {names}", "err")
            except Exception as e:
                diag_write(f"  ✗ {label} импорт: {e}", "err")
        diag_write("")

        diag_write("=== Ollama ===", "head")
        base = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        try:
            with urllib.request.urlopen(base.rstrip("/") + "/api/tags", timeout=2) as r:
                data = json.loads(r.read().decode("utf-8", errors="replace"))
                models = [m.get("name", "") for m in data.get("models", [])]
            diag_write(f"  ✓ Сервер доступен: {base}", "ok")
            diag_write(f"  Модели: {', '.join(models) if models else '(пусто)'}")
            for req in ("qwen2.5:7b", "qwen2.5vl:7b"):
                present = any(req in m or m.startswith(req.split(":")[0])
                              for m in models)
                diag_write(f"  {'✓' if present else '✗'} {req}",
                           "ok" if present else "warn")
        except Exception as e:
            diag_write(f"  ✗ Сервер недоступен ({base}): {e}", "err")
            diag_write("  Убедитесь, что выполнен `ollama serve`.", "warn")

    diag_btn_frame = ttk.Frame(diag_tab)
    diag_btn_frame.pack(fill=tk.X, side=tk.BOTTOM, pady=(8, 0))
    ttk.Button(diag_btn_frame, text="🔍 Проверить окружение",
               command=run_diagnostics).pack(side=tk.LEFT)

    def log_append(line: str):
        log_widget.configure(state=tk.NORMAL)
        lower = line.lower()
        tag = None
        if "ошибка" in lower or "error" in lower or "traceback" in lower or "fail" in lower:
            tag = "err"
        elif "warn" in lower or "предупрежд" in lower or "missing" in lower:
            tag = "warn"
        elif line.startswith("===") or line.startswith("──"):
            tag = "head"
        elif "✓" in line or "готово" in lower:
            tag = "ok"
        log_widget.insert(tk.END, line + "\n", tag)
        log_widget.see(tk.END)
        log_widget.configure(state=tk.DISABLED)

    def set_running(flag: bool):
        state["running"] = flag
        if flag:
            start_btn.configure(state=tk.DISABLED)
            stop_btn.configure(state=tk.NORMAL)
            rollback_btn.configure(state=tk.DISABLED)
            progress.start(12)
            status_var.set("⏳ Выполняется… (LLM может работать несколько минут)")
        else:
            start_btn.configure(state=tk.NORMAL)
            stop_btn.configure(state=tk.DISABLED)
            progress.stop()
            status_var.set("Готов")
            refresh_rollback_btn()

    def stop_process():
        proc = state["proc"]
        if proc and proc.poll() is None:
            log_append("[GUI] Остановка процесса…")
            try:
                if sys.platform == "win32":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                else:
                    proc.terminate()
            except Exception as e:
                log_append(f"[GUI] Не удалось остановить: {e}")

    def launch_worker(cmd, env_extra, header_lines, is_rollback=False, dry=False):
        if state["running"]:
            return
        for line in header_lines:
            log_append(line)

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env.update(env_extra)

        creationflags = 0
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=str(PROJECT_ROOT),
                env=env,
                creationflags=creationflags,
            )
        except Exception as e:
            log_append(f"[GUI] Не удалось запустить процесс: {e}")
            messagebox.showerror("Ошибка запуска", str(e))
            return

        state["proc"] = proc
        set_running(True)

        def reader():
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    line = line.rstrip("\r\n")
                    root.after(0, log_append, line)
            except Exception as e:
                root.after(0, log_append, f"[GUI] Ошибка чтения потока: {e}")
            finally:
                proc.wait()
                rc = proc.returncode
                root.after(0, finish_run, rc, is_rollback, dry)

        threading.Thread(target=reader, daemon=True).start()

    def finish_run(rc: int, is_rollback: bool, dry: bool):
        state["proc"] = None
        set_running(False)
        log_append("")
        if rc == 0:
            if is_rollback:
                log_append("[GUI] ✓ Откат выполнен")
            else:
                log_append(f"[GUI] ✓ Завершено успешно{' (dry-run)' if dry else ''}")
        else:
            log_append(f"[GUI] ✗ Процесс завершился с кодом {rc}")
        refresh_plan()
        refresh_rollback_btn()
        if not dry and rc == 0 and not is_rollback:
            status_var.set("Готов — файлы отсортированы")
        elif is_rollback and rc == 0:
            status_var.set("Готов — откат выполнен")

    def start_sort():
        if state["running"]:
            return
        directory = path_var.get().strip()
        if not directory or not os.path.isdir(directory):
            messagebox.showwarning("Нет папки", "Выберите существующую папку.")
            return

        directory = os.path.abspath(directory)
        dry = mode_var.get() == "dry"
        prefs = prefs_text.get("1.0", tk.END).strip()
        state["last_dir"] = directory

        cmd = [sys.executable, "-u", str(Path(__file__).resolve()),
               "--worker", directory]
        if dry:
            cmd.append("--dry-run")

        env_extra = {"SORTER_USER_PREFERENCES": prefs}
        header = [
            "",
            "=" * 60,
            f"[GUI] Папка: {directory}",
            f"[GUI] Режим: {'ПРЕДПРОСМОТР (dry-run)' if dry else 'РЕАЛЬНАЯ СОРТИРОВКА'}",
        ]
        if prefs:
            header.append(f"[GUI] Предпочтения: {prefs}")
        header.append("=" * 60)

        launch_worker(cmd, env_extra, header, is_rollback=False, dry=dry)

    def start_rollback():
        if state["running"]:
            return
        p = path_var.get().strip()
        if not p or not os.path.isdir(p):
            messagebox.showwarning("Нет папки", "Выберите папку.")
            return
        p = os.path.abspath(p)
        bp = _rollback_backup_path(p)
        if not bp.exists():
            messagebox.showinfo("Откат", "Backup для этой папки не найден.")
            return
        if not messagebox.askyesno(
            "Откат",
            f"Вернуть файлы в исходное состояние?\n\nBackup: {bp}",
        ):
            return

        cmd = [sys.executable, "-u", str(Path(__file__).resolve()),
               "--rollback", p]
        header = [
            "",
            "=" * 60,
            f"[GUI] ОТКАТ папки: {p}",
            "=" * 60,
        ]
        launch_worker(cmd, {}, header, is_rollback=True, dry=False)

    start_btn.configure(command=start_sort)
    stop_btn.configure(command=stop_process)
    rollback_btn.configure(command=start_rollback)

    def on_close():
        if state["running"]:
            if not messagebox.askokcancel(
                "Процесс выполняется",
                "Сортировка ещё идёт. Остановить процесс и выйти?",
            ):
                return
            stop_process()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    path_entry.bind("<Return>", lambda e: start_sort())

    refresh_plan()
    refresh_rollback_btn()
    root.after(200, run_diagnostics)

    if len(sys.argv) > 1 and not sys.argv[1].startswith("--"):
        candidate = sys.argv[1]
        if os.path.isdir(candidate):
            path_var.set(os.path.abspath(candidate))

    root.mainloop()


# ════════════════════════════════════════════════════════════════════
#  Точка входа
# ════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    if "--worker" in sys.argv:
        idx = sys.argv.index("--worker")
        if idx + 1 < len(sys.argv):
            target_dir = sys.argv[idx + 1]
            dry = "--dry-run" in sys.argv
            sys.exit(run_worker(target_dir, dry))
        print("Usage: gui.py --worker <directory> [--dry-run]", file=sys.stderr)
        sys.exit(2)

    if "--rollback" in sys.argv:
        idx = sys.argv.index("--rollback")
        if idx + 1 < len(sys.argv):
            sys.exit(run_rollback_worker(sys.argv[idx + 1]))
        print("Usage: gui.py --rollback <directory>", file=sys.stderr)
        sys.exit(2)

    run_gui()