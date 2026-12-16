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
import time as _time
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

SETTINGS_FILE = PROJECT_ROOT / "gui_settings.json"

WHITELIST_ROOTS = {
    "Animals", "Art", "Business", "Construction", "Culture", "Documents",
    "Education", "Entertainment", "Food", "Games", "Geography", "Health",
    "History", "Language", "Literature", "Media", "Nature", "People",
    "Politics", "Science", "Technology", "Travel", "Urban", "Vehicles",
    "Work", "Other", "Unsorted",
}

PREF_PLACEHOLDER = (
    "Например: не создавай Other; .h-файлы клади рядом с .c; "
    "объедини Algorithms/Math в Algorithms; всё про животных — в Animals/…"
)
REFINE_PLACEHOLDER = (
    "Опишите, что изменить в готовом плане. Например: "
    "«объедини Algorithms/Math и Algorithms/BinarySearch в Algorithms»; "
    "«переименуй Nature/AutumnScene → Nature/Autumn»; "
    "«перенеси все .h-файлы в Technology/Programming/C»; "
    "«убери пустую папку Sets»"
)
PATH_PLACEHOLDER = "Выберите папку или вставьте путь…"


# ─────────────────────────────────────────────────────────────
#  Локальные файловые утилиты (не зависим от graph.py)
# ─────────────────────────────────────────────────────────────
def _long(path: str) -> str:
    if os.name != "nt":
        return path
    p = os.path.abspath(path)
    if len(p) < 240 or p.startswith("\\\\?\\"):
        return p
    return "\\\\?\\" + p


def _exists(path: str) -> bool:
    try:
        return os.path.exists(_long(path))
    except OSError:
        return False


def _safe_move_local(src: str, dst: str) -> str:
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(_long(parent), exist_ok=True)

    final_dst = dst
    if _exists(final_dst):
        base, ext = os.path.splitext(dst)
        n = 1
        while _exists(final_dst):
            final_dst = f"{base}_{n}{ext}"
            n += 1

    shutil.move(_long(src), _long(final_dst))
    return final_dst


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


def _strip_folder_prefix(parts: list[str], folder_ctx: str) -> list[str]:
    if folder_ctx and len(parts) >= 2:
        if (parts[0].lower() == folder_ctx.lower()
                and parts[1] in WHITELIST_ROOTS):
            return parts[1:]
    return parts


# ════════════════════════════════════════════════════════════════════
#  WORKER MODES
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


def run_refine_worker(directory: str) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    os.chdir(str(PROJECT_ROOT))
    directory = os.path.abspath(directory)
    instruction = os.environ.get("SORTER_REFINE_PROMPT", "").strip()

    if not instruction:
        print("[FATAL] Пустая инструкция (SORTER_REFINE_PROMPT)", flush=True)
        return 1

    try:
        import src.agent.directory_agent.Teg_analyser as ta
    except Exception as e:
        print(f"[FATAL] Не удалось импортировать Teg_analyser: {e}", flush=True)
        traceback.print_exc()
        return 1

    if not hasattr(ta, "refine_tree_by_prompt"):
        print("[FATAL] Teg_analyser.refine_tree_by_prompt не найдена.", flush=True)
        return 1

    folder_ctx = os.path.basename(os.path.normpath(directory))
    print(f"[refine] folder_context: {folder_ctx}", flush=True)
    print(f"[refine] instruction: {instruction}", flush=True)

    try:
        result = ta.refine_tree_by_prompt(directory, instruction,
                                           folder_context=folder_ctx)
    except KeyboardInterrupt:
        print("\n[!] Прервано.", flush=True)
        return 1
    except Exception:
        print("\n[FATAL] Ошибка refine:", flush=True)
        traceback.print_exc()
        return 1

    print("", flush=True)
    print("=" * 60, flush=True)
    print("=== РЕЗУЛЬТАТ ДОРАБОТКИ ===", flush=True)
    print("=" * 60, flush=True)
    print(f"ok       : {result.get('ok')}", flush=True)
    print(f"applied  : {len(result.get('applied', []))}", flush=True)
    print(f"skipped  : {len(result.get('skipped', []))}", flush=True)
    print(f"changes  : {len(result.get('changes', []))}", flush=True)
    ftd = result.get("folders_to_delete", [])
    if ftd:
        print(f"folders_to_delete : {len(ftd)}", flush=True)
        for f in ftd:
            print(f"  · {f}", flush=True)
    if result.get("error"):
        print(f"error    : {result['error']}", flush=True)
    if result.get("note"):
        print(f"note     : {result['note']}", flush=True)
    print("", flush=True)

    applied = result.get("applied", [])
    skipped_preview = result.get("skipped", [])
    if applied:
        print("Применённые операции:", flush=True)
        for line in applied:
            print(f"  ✓ {line}", flush=True)
    else:
        if (result.get("ok") and not result.get("changes")
                and not ftd and not skipped_preview):
            print("  ⚠ LLM не предложил применимых операций.", flush=True)
            print("    Возможно, формулировка не распознана — попробуйте "
                  "переформулировать (напр. «удали пустую папку X», "
                  "«перемести файлы из X в Y»).", flush=True)
        elif skipped_preview:
            print("  (все предложенные операции отклонены — см. skipped)",
                  flush=True)
        else:
            print("  (операций не применено)", flush=True)

    skipped = result.get("skipped", [])
    if skipped:
        print("", flush=True)
        print(f"Пропущено ({len(skipped)}):", flush=True)
        for s in skipped[:20]:
            why = s.get("why", "") if isinstance(s, dict) else str(s)
            print(f"  · {why}", flush=True)

    changes = result.get("changes", [])
    if changes:
        print("", flush=True)
        print(f"Изменения по файлам ({len(changes)}):", flush=True)
        for ch in changes:
            print(f"  {ch['file']}: {ch['from']} → {ch['to']}", flush=True)

    if ftd:
        print("", flush=True)
        print(f"Папки к удалению ({len(ftd)}):", flush=True)
        for f in ftd:
            print(f"  · {f}", flush=True)
        print("  → перейдите во вкладку «План» и нажмите "
              "«Применить план» — папки будут удалены вместе с перемещениями.",
              flush=True)

    return 0 if result.get("ok") else 1


def run_apply_plan_worker(directory: str) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    os.chdir(str(PROJECT_ROOT))
    directory = os.path.abspath(directory)
    folder_ctx = os.path.basename(os.path.normpath(directory))

    if not os.path.isdir(directory):
        print(f"[apply-plan] Папка не найдена: {directory}", flush=True)
        return 1

    np = DIRECTORY_AGENT_DIR / "new_paths.json"
    if not np.exists():
        print(f"[apply-plan] new_paths.json не найден: {np}", flush=True)
        return 1

    try:
        paths = json.loads(np.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[apply-plan] не удалось прочитать new_paths.json: {e}", flush=True)
        return 1

    if not isinstance(paths, list) or not paths:
        print("[apply-plan] пустой план — нечего применять.", flush=True)
        return 0

    print(f"[apply-plan] Папка: {directory}", flush=True)
    print(f"[apply-plan] folder_context: {folder_ctx!r}", flush=True)
    print(f"[apply-plan] В плане: {len(paths)} путей", flush=True)

    all_files: dict[str, list[str]] = {}
    for root, _dirs, files in os.walk(directory):
        for f in files:
            all_files.setdefault(f, []).append(os.path.join(root, f))

    dups = {k: v for k, v in all_files.items() if len(v) > 1}
    if dups:
        print(f"[apply-plan] ВНИМАНИЕ: дубли имён в папке: "
              f"{list(dups.keys())[:10]}", flush=True)

    total = sum(len(v) for v in all_files.values())
    print(f"[apply-plan] Файлов в папке: {total}", flush=True)

    moved = []
    errors = []
    skipped_already = 0
    moved_abs = set()
    dir_abs = os.path.abspath(directory)

    for path_str in paths:
        if not isinstance(path_str, str) or ("/" not in path_str and "\\" not in path_str):
            continue
        parts = [p for p in path_str.replace("\\", "/").split("/")
                 if p and p not in (".", "..")]
        parts = _strip_folder_prefix(parts, folder_ctx)
        if len(parts) < 2:
            errors.append({"file": path_str, "error": "bad path (too short)"})
            print(f"[apply-plan] ERR bad path: {path_str!r}", flush=True)
            continue
        if parts[0] not in WHITELIST_ROOTS:
            errors.append({"file": path_str,
                           "error": f"bad root: {parts[0]!r}"})
            print(f"[apply-plan] ERR bad root: {path_str!r} "
                  f"({parts[0]!r} not in whitelist)", flush=True)
            continue

        fname = parts[-1]
        dst = os.path.join(directory, *parts)
        dst_abs = os.path.abspath(dst)

        try:
            if os.path.commonpath([dir_abs, dst_abs]) != dir_abs:
                errors.append({"file": fname, "error": "destination outside dir"})
                print(f"[apply-plan] ERR outside: {dst}", flush=True)
                continue
        except ValueError:
            errors.append({"file": fname, "error": "different drive"})
            continue

        candidates = all_files.get(fname, [])
        src_cands = []
        for c in candidates:
            c_abs = os.path.abspath(c)
            if c_abs == dst_abs:
                continue
            if c_abs in moved_abs:
                continue
            if not os.path.exists(c):
                continue
            src_cands.append(c)

        if not src_cands:
            if os.path.exists(dst):
                skipped_already += 1
            else:
                errors.append({"file": fname, "error": "source not found"})
                print(f"[apply-plan] ERR {fname}: source not found", flush=True)
            continue

        src = min(src_cands, key=lambda p: p.count(os.sep))
        src_abs = os.path.abspath(src)

        if _exists(dst):
            print(f"[apply-plan] ⚠ dst уже существует, будет переименован: "
                  f"{dst}", flush=True)

        try:
            final = _safe_move_local(src, dst)
            moved.append({"from": src, "to": final})
            moved_abs.add(src_abs)
            print(f"[apply-plan] {src} → {final}", flush=True)
        except Exception as e:
            errors.append({"file": fname, "error": str(e)})
            print(f"[apply-plan] ERR {fname}: {e}", flush=True)

    # ── Удаление папок по folders_to_delete.json ──
    ftd_path = DIRECTORY_AGENT_DIR / "folders_to_delete.json"
    if ftd_path.exists():
        try:
            to_del = json.loads(ftd_path.read_text(encoding="utf-8"))
            if isinstance(to_del, list):
                deleted_n = 0
                skipped_nonempty = 0
                for rel in to_del:
                    if not isinstance(rel, str) or "/" not in rel:
                        continue
                    full = os.path.join(directory, *rel.split("/"))
                    if not os.path.isdir(full):
                        print(f"[apply-plan] пропуск (нет папки): {rel}",
                              flush=True)
                        continue
                    try:
                        if not os.listdir(full):
                            os.rmdir(full)
                            deleted_n += 1
                            print(f"[apply-plan] удалена пустая папка: {rel}",
                                  flush=True)
                        else:
                            skipped_nonempty += 1
                            print(f"[apply-plan] пропуск (не пуста): {rel}",
                                  flush=True)
                    except Exception as e:
                        print(f"[apply-plan] ERR rmdir {rel}: {e}", flush=True)
                if deleted_n or skipped_nonempty:
                    print(f"[apply-plan] папок удалено: {deleted_n}, "
                          f"пропущено (не пустые): {skipped_nonempty}",
                          flush=True)
            ftd_path.unlink(missing_ok=True)
        except Exception as e:
            print(f"[apply-plan] warn folders_to_delete: {e}", flush=True)

    _clear_empty_dirs(directory)

    if moved:
        try:
            bp = _rollback_backup_path(directory)
            bp.parent.mkdir(parents=True, exist_ok=True)
            existing = {"moved": [], "directory": directory,
                        "timestamp": _time.time()}
            if bp.exists():
                try:
                    existing = json.loads(bp.read_text(encoding="utf-8"))
                except Exception:
                    pass
            existing.setdefault("moved", []).extend(moved)
            existing["timestamp"] = _time.time()
            existing["directory"] = directory
            bp.write_text(json.dumps(existing, ensure_ascii=False, indent=2),
                          encoding="utf-8")
            print(f"[apply-plan] backup: {bp}", flush=True)
        except Exception as e:
            print(f"[apply-plan] warn backup: {e}", flush=True)

    print("", flush=True)
    print("=" * 60, flush=True)
    print(f"[apply-plan] ИТОГ: перемещено={len(moved)}, "
          f"уже_на_месте={skipped_already}, ошибок={len(errors)}", flush=True)
    print("=" * 60, flush=True)

    if moved == 0 and skipped_already > 0 and not errors:
        print("[apply-plan] Все файлы уже на своих местах — "
              "план уже был применён ранее (или файлы отсортированы "
              "«Реальной сортировкой»).", flush=True)
    if moved == 0 and errors and not skipped_already:
        print("[apply-plan] Ничего не перемещено. Возможно, new_paths.json "
              "создан для другой папки. Сгенерируйте план заново для "
              "текущей папки.", flush=True)
    if errors:
        print(f"[apply-plan] Ошибок: {len(errors)} (первые 10):", flush=True)
        for e in errors[:10]:
            print(f"  · {e['file']}: {e['error']}", flush=True)

    return 0 if not errors else 1


# ════════════════════════════════════════════════════════════════════
#  GUI
# ════════════════════════════════════════════════════════════════════
def run_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    from tkinter.scrolledtext import ScrolledText

    # ── Палитра ───────────────────────────────────────────────────
    BG           = "#0f1115"
    PANEL        = "#161a20"
    PANEL_ALT    = "#1c2128"
    INPUT_BG     = "#0d1117"
    BORDER       = "#2a313c"
    BORDER_SOFT  = "#21262d"
    FG           = "#e6edf3"
    MUTED        = "#8b949e"
    SUBTLE       = "#6e7681"
    ACCENT       = "#2f81f7"
    ACCENT_HOVER = "#388bfd"
    ACCENT_DOWN  = "#1f6feb"
    SUCCESS      = "#3fb950"
    WARN         = "#d29922"
    DANGER       = "#f85149"
    CHIP_BG      = "#1f2937"
    CHIP_BORDER  = "#30363d"

    FONT_UI      = ("Segoe UI", 10)
    FONT_UI_BOLD = ("Segoe UI", 10, "bold")
    FONT_MONO    = ("Consolas", 10)
    FONT_MONO_S  = ("Consolas", 9)
    FONT_TITLE   = ("Segoe UI", 17, "bold")
    FONT_SECTION = ("Segoe UI", 9, "bold")

    # ── Окно ──────────────────────────────────────────────────────
    root = tk.Tk()
    root.title("AI File Sorter")
    root.configure(bg=BG)

    W, H = 1180, 900
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    x = max(0, (sw - W) // 2)
    y = max(0, (sh - H) // 2 - 20)
    root.geometry(f"{W}x{H}+{x}+{y}")
    root.minsize(960, 700)

    icon_file = PROJECT_ROOT / "app.ico"
    if icon_file.exists():
        try:
            root.iconbitmap(str(icon_file))
        except Exception:
            pass

    # ── Стили ─────────────────────────────────────────────────────
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass

    style.configure(".", background=BG, foreground=FG,
                    fieldbackground=INPUT_BG, bordercolor=BORDER,
                    font=FONT_UI)
    style.configure("TFrame", background=BG)
    style.configure("Panel.TFrame", background=PANEL)
    style.configure("TLabel", background=BG, foreground=FG, font=FONT_UI)
    style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=FONT_UI)

    style.configure("TEntry",
                    fieldbackground=INPUT_BG, foreground=FG,
                    insertcolor=FG, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER,
                    padding=(10, 8))
    style.map("TEntry",
              bordercolor=[("focus", ACCENT)],
              lightcolor=[("focus", ACCENT)],
              darkcolor=[("focus", ACCENT)])

    style.configure("TButton",
                    background=PANEL_ALT, foreground=FG,
                    bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                    focuscolor=PANEL_ALT, padding=(12, 7),
                    font=FONT_UI, relief="flat")
    style.map("TButton",
              background=[("active", "#2a313c"), ("pressed", "#232a34"),
                          ("disabled", "#1a1f26")],
              foreground=[("disabled", "#6e7681")])

    style.configure("Accent.TButton",
                    background=ACCENT, foreground="#ffffff",
                    bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT,
                    focuscolor=ACCENT, padding=(18, 10),
                    font=("Segoe UI", 10, "bold"), relief="flat")
    style.map("Accent.TButton",
              background=[("active", ACCENT_HOVER), ("pressed", ACCENT_DOWN),
                          ("disabled", "#1e3a5f")],
              foreground=[("disabled", "#8da9c7")])

    style.configure("Danger.TButton",
                    background="#3a1c1c", foreground=DANGER,
                    bordercolor="#5a2b2b", lightcolor="#5a2b2b",
                    darkcolor="#5a2b2b", focuscolor="#3a1c1c",
                    padding=(14, 8), font=FONT_UI_BOLD, relief="flat")
    style.map("Danger.TButton",
              background=[("active", "#4d2323"), ("pressed", "#2e1616"),
                          ("disabled", "#1f1414")],
              foreground=[("disabled", "#6e5555")])

    style.configure("SegOn.TButton",
                    background=ACCENT, foreground="#ffffff",
                    bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT,
                    focuscolor=ACCENT, padding=(16, 8),
                    font=("Segoe UI", 10, "bold"), relief="flat")
    style.map("SegOn.TButton",
              background=[("active", ACCENT_HOVER), ("pressed", ACCENT_DOWN)])

    style.configure("SegOff.TButton",
                    background=PANEL_ALT, foreground=MUTED,
                    bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                    focuscolor=PANEL_ALT, padding=(16, 8),
                    font=FONT_UI, relief="flat")
    style.map("SegOff.TButton",
              background=[("active", "#252d38")],
              foreground=[("active", FG)])

    style.configure("Icon.TButton",
                    background=PANEL_ALT, foreground=FG,
                    bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                    focuscolor=PANEL_ALT, padding=(9, 7),
                    font=FONT_UI, relief="flat")
    style.map("Icon.TButton",
              background=[("active", "#2a313c"), ("disabled", "#1a1f26")],
              foreground=[("disabled", "#6e7681")])

    style.configure("TNotebook", background=BG, bordercolor=BORDER,
                    tabmargins=(0, 0, 0, 0))
    style.configure("TNotebook.Tab",
                    background=PANEL, foreground=MUTED,
                    padding=(16, 9), borderwidth=0,
                    font=("Segoe UI", 10))
    style.map("TNotebook.Tab",
              background=[("selected", BG), ("active", PANEL_ALT)],
              foreground=[("selected", FG), ("active", FG)])

    style.configure("Treeview",
                    background=PANEL, fieldbackground=PANEL,
                    foreground=FG, rowheight=26, bordercolor=PANEL,
                    font=FONT_MONO_S, relief="flat")
    style.configure("Treeview.Heading",
                    background=PANEL_ALT, foreground=MUTED,
                    relief="flat", padding=(8, 6),
                    font=("Segoe UI", 9, "bold"))
    style.map("Treeview.Heading",
              background=[("active", "#252d38")],
              foreground=[("active", FG)])
    style.map("Treeview",
              background=[("selected", "#1f3a5f")],
              foreground=[("selected", FG)])

    style.configure("Horizontal.TProgressbar",
                    troughcolor=PANEL_ALT, background=ACCENT,
                    bordercolor=PANEL_ALT, lightcolor=ACCENT, darkcolor=ACCENT,
                    thickness=6)
    style.configure("Vertical.TScrollbar",
                    background=PANEL_ALT, troughcolor=PANEL,
                    bordercolor=PANEL, arrowcolor=MUTED,
                    lightcolor=PANEL_ALT, darkcolor=PANEL_ALT)
    style.configure("Horizontal.TScrollbar",
                    background=PANEL_ALT, troughcolor=PANEL,
                    bordercolor=PANEL, arrowcolor=MUTED,
                    lightcolor=PANEL_ALT, darkcolor=PANEL_ALT)

    # ── Состояние ─────────────────────────────────────────────────
    state = {
        "proc": None,
        "running": False,
        "last_dir": "",
        "plan_data": [],
        "plan_sort_col": "num",
        "plan_sort_rev": False,
        "ollama_ok": None,
        "models_ok": None,
        "agents_ok": None,
        "prompts_ok": None,
    }
    spinner_frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    spin_idx = {"i": 0}
    status_base = {"text": "Готов"}

    def _load_settings() -> dict:
        if not SETTINGS_FILE.exists():
            return {}
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_settings() -> None:
        try:
            data = {
                "path": _entry_get(path_entry, PATH_PLACEHOLDER),
                "prefs": _text_get(prefs_text, PREF_PLACEHOLDER),
                "refine": _text_get(refine_text, REFINE_PLACEHOLDER),
                "mode": mode_var.get(),
                "geometry": root.geometry(),
            }
            SETTINGS_FILE.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _entry_get(entry, placeholder):
        v = entry.get().strip()
        return "" if v == placeholder else v

    def _entry_attach(entry, placeholder):
        var = tk.StringVar()
        entry.configure(textvariable=var)

        def on_in(_):
            if var.get() == placeholder:
                var.set("")

        def on_out(_):
            if not var.get().strip():
                var.set(placeholder)

        var.set(placeholder)
        entry.bind("<FocusIn>", on_in)
        entry.bind("<FocusOut>", on_out)
        return var

    def _text_get(text, placeholder):
        v = text.get("1.0", "end-1c").strip()
        return "" if v == placeholder else v

    def _text_attach(text, placeholder):
        text.insert("1.0", placeholder)
        text.configure(fg=SUBTLE)

        def on_in(_):
            if text.get("1.0", "end-1c") == placeholder:
                text.delete("1.0", "end")
                text.configure(fg=FG)

        def on_out(_):
            if not text.get("1.0", "end-1c").strip():
                text.insert("1.0", placeholder)
                text.configure(fg=SUBTLE)

        text.bind("<FocusIn>", on_in)
        text.bind("<FocusOut>", on_out)

    def _text_set(text, placeholder, value):
        text.delete("1.0", "end")
        if value:
            text.insert("1.0", value)
            text.configure(fg=FG)
        else:
            text.insert("1.0", placeholder)
            text.configure(fg=SUBTLE)

    def _entry_set(var, placeholder, value):
        var.set(value if value else placeholder)

    class Tooltip:
        def __init__(self, widget, text):
            self.widget = widget
            self.text = text
            self.tip = None
            self.job = None
            widget.bind("<Enter>", self._schedule, add="+")
            widget.bind("<Leave>", self._hide, add="+")

        def _schedule(self, _):
            self.job = self.widget.after(500, self._show)

        def _show(self):
            if self.tip or not self.text:
                return
            try:
                x = self.widget.winfo_rootx() + 16
                y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
                self.tip = tk.Toplevel(self.widget)
                self.tip.wm_overrideredirect(True)
                self.tip.wm_geometry(f"+{x}+{y}")
                lbl = tk.Label(
                    self.tip, text=self.text,
                    bg="#1c2128", fg=FG,
                    font=("Segoe UI", 9), padx=10, pady=6,
                    highlightthickness=1, highlightbackground=BORDER,
                )
                lbl.pack()
            except Exception:
                pass

        def _hide(self, _):
            if self.job:
                try:
                    self.widget.after_cancel(self.job)
                except Exception:
                    pass
                self.job = None
            if self.tip:
                try:
                    self.tip.destroy()
                except Exception:
                    pass
                self.tip = None

    def make_card(parent, section_title: str, pad_top=6):
        outer = tk.Frame(parent, bg=BORDER)
        outer.pack(fill=tk.X, padx=16, pady=(pad_top, 0))
        inner = tk.Frame(outer, bg=PANEL)
        inner.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)
        if section_title:
            tk.Label(inner, text=section_title, bg=PANEL, fg=SUBTLE,
                     font=FONT_SECTION, anchor="w").pack(
                fill=tk.X, padx=14, pady=(10, 4))
        return inner

    def make_chip(parent, text, fg, dot_color):
        chip = tk.Frame(parent, bg=CHIP_BG,
                        highlightthickness=1, highlightbackground=CHIP_BORDER)
        tk.Label(chip, text="●", bg=CHIP_BG, fg=dot_color,
                 font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(8, 4), pady=4)
        lbl = tk.Label(chip, text=text, bg=CHIP_BG, fg=fg, font=FONT_UI)
        lbl.pack(side=tk.LEFT, padx=(0, 10), pady=4)
        return chip, lbl

    # HEADER
    header = tk.Frame(root, bg=BG)
    header.pack(fill=tk.X, padx=16, pady=(14, 4))

    title_row = tk.Frame(header, bg=BG)
    title_row.pack(fill=tk.X)
    tk.Label(title_row, text="🤖", bg=BG, fg=FG,
             font=("Segoe UI Emoji", 20)).pack(side=tk.LEFT)
    tk.Label(title_row, text="  AI File Sorter", bg=BG, fg=FG,
             font=FONT_TITLE).pack(side=tk.LEFT)

    sub_row = tk.Frame(header, bg=BG)
    sub_row.pack(fill=tk.X, pady=(2, 0))
    tk.Label(
        sub_row,
        text="Локальная сортировка файлов · Text + Image + Code агенты "
             "→ Directory Agent (Qwen 2.5:7B)",
        bg=BG, fg=MUTED, font=("Segoe UI", 9),
    ).pack(side=tk.LEFT)

    tk.Frame(root, bg=BORDER_SOFT, height=1).pack(fill=tk.X, padx=16, pady=(10, 4))

    # CARD: TARGET FOLDER
    card_path = make_card(root, "ЦЕЛЕВАЯ ПАПКА")

    path_row = tk.Frame(card_path, bg=PANEL)
    path_row.pack(fill=tk.X, padx=14, pady=(4, 8))

    tk.Label(path_row, text="Путь", bg=PANEL, fg=MUTED,
             font=FONT_UI).pack(side=tk.LEFT, padx=(0, 8))

    path_entry = ttk.Entry(path_row, font=FONT_MONO)
    path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
    path_var = _entry_attach(path_entry, PATH_PLACEHOLDER)

    def browse():
        p = filedialog.askdirectory(title="Выберите папку для сортировки")
        if p:
            path_var.set(p)

    def open_folder():
        p = _entry_get(path_entry, PATH_PLACEHOLDER)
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

    def paste_path():
        try:
            clip = root.clipboard_get()
        except Exception:
            return
        clip = clip.strip().strip('"').strip("'")
        if os.path.isdir(clip):
            path_var.set(clip)
        else:
            messagebox.showwarning("Из буфера", "В буфере нет пути к папке.")

    btn_browse = ttk.Button(path_row, text="Обзор…", command=browse)
    btn_browse.pack(side=tk.LEFT)
    Tooltip(btn_browse, "Открыть диалог выбора папки  (Ctrl+O)")

    btn_open = ttk.Button(path_row, text="📂", style="Icon.TButton",
                          command=open_folder)
    btn_open.pack(side=tk.LEFT, padx=(6, 0))
    Tooltip(btn_open, "Открыть папку в проводнике")

    btn_paste = ttk.Button(path_row, text="📋", style="Icon.TButton",
                           command=paste_path)
    btn_paste.pack(side=tk.LEFT, padx=(6, 0))
    Tooltip(btn_paste, "Вставить путь из буфера")

    chips_row = tk.Frame(card_path, bg=PANEL)
    chips_row.pack(fill=tk.X, padx=14, pady=(0, 12))

    chip_text, lbl_text = make_chip(chips_row, "Текст · 0", FG, "#3b82f6")
    chip_img, lbl_img = make_chip(chips_row, "Изображения · 0", FG, "#10b981")
    chip_code, lbl_code = make_chip(chips_row, "Код · 0", FG, "#a855f7")
    chip_other, lbl_other = make_chip(chips_row, "Прочие · 0", MUTED, "#6b7280")
    for c in (chip_text, chip_img, chip_code, chip_other):
        c.pack(side=tk.LEFT, padx=(0, 8))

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

    def refresh_chips(*_):
        refresh_rollback_btn()
        p = _entry_get(path_entry, PATH_PLACEHOLDER)
        if not p or not os.path.isdir(p):
            lbl_text.configure(text="Текст · 0")
            lbl_img.configure(text="Изображения · 0")
            lbl_code.configure(text="Код · 0")
            lbl_other.configure(text="Прочие · 0")
            return
        counts = {"text_agent": 0, "image_agent": 0, "coding_agent": 0, "other": 0}
        try:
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
        except Exception:
            pass
        lbl_text.configure(text=f"Текст · {counts['text_agent']}")
        lbl_img.configure(text=f"Изображения · {counts['image_agent']}")
        lbl_code.configure(text=f"Код · {counts['coding_agent']}")
        lbl_other.configure(text=f"Прочие · {counts['other']}")

    path_var.trace_add("write", refresh_chips)

    # CARD: PREFERENCES
    card_prefs = make_card(root, "ПРЕДПОЧТЕНИЯ ПОЛЬЗОВАТЕЛЯ · приоритет над правилами")

    prefs_text = tk.Text(
        card_prefs, height=3, bg=INPUT_BG, fg=FG,
        insertbackground=FG, font=FONT_MONO, wrap=tk.WORD,
        relief="flat", borderwidth=0,
        highlightthickness=1, highlightbackground=BORDER,
        highlightcolor=ACCENT,
        padx=10, pady=8,
    )
    prefs_text.pack(fill=tk.X, padx=14, pady=(4, 6))
    _text_attach(prefs_text, PREF_PLACEHOLDER)

    prefs_footer = tk.Frame(card_prefs, bg=PANEL)
    prefs_footer.pack(fill=tk.X, padx=14, pady=(0, 10))

    prefs_count_var = tk.StringVar(value="Символов: 0")

    def update_prefs_count(*_):
        v = _text_get(prefs_text, PREF_PLACEHOLDER)
        prefs_count_var.set(f"Символов: {len(v)}")

    prefs_text.bind("<KeyRelease>", update_prefs_count)

    tk.Label(prefs_footer, textvariable=prefs_count_var,
             bg=PANEL, fg=SUBTLE, font=("Segoe UI", 9)).pack(side=tk.LEFT)

    def clear_prefs():
        _text_set(prefs_text, PREF_PLACEHOLDER, "")
        update_prefs_count()

    ttk.Button(prefs_footer, text="Очистить",
               command=clear_prefs).pack(side=tk.RIGHT)

    # CARD: CONTROLS
    card_ctrl = make_card(root, "")

    ctrl_row = tk.Frame(card_ctrl, bg=PANEL)
    ctrl_row.pack(fill=tk.X, padx=14, pady=12)

    seg_frame = tk.Frame(ctrl_row, bg=BORDER)
    seg_frame.pack(side=tk.LEFT)
    seg_inner = tk.Frame(seg_frame, bg=PANEL)
    seg_inner.pack(padx=1, pady=1)

    mode_var = tk.StringVar(value="real")

    btn_real = ttk.Button(seg_inner, text="●  Реальная сортировка")
    btn_dry = ttk.Button(seg_inner, text="○  Предпросмотр")
    btn_real.pack(side=tk.LEFT)
    btn_dry.pack(side=tk.LEFT)
    Tooltip(btn_real, "Запускает агентов и перемещает файлы (перезаписывает new_paths.json)")
    Tooltip(btn_dry, "Только считает пути, файлы не двигаются — удобно для проверки")

    def set_mode(m):
        mode_var.set(m)
        btn_real.configure(
            style="SegOn.TButton" if m == "real" else "SegOff.TButton")
        btn_dry.configure(
            style="SegOn.TButton" if m == "dry" else "SegOff.TButton")

    btn_real.configure(command=lambda: set_mode("real"))
    btn_dry.configure(command=lambda: set_mode("dry"))
    set_mode("real")

    rollback_btn = ttk.Button(ctrl_row, text="↩  Откатить", state=tk.DISABLED)
    rollback_btn.pack(side=tk.RIGHT, padx=(8, 0))
    Tooltip(rollback_btn, "Вернуть файлы в исходное состояние (использует backup)")

    stop_btn = ttk.Button(ctrl_row, text="■  Стоп", style="Danger.TButton",
                          state=tk.DISABLED)
    stop_btn.pack(side=tk.RIGHT, padx=(8, 0))

    start_btn = ttk.Button(ctrl_row, text="▶  Запустить", style="Accent.TButton")
    start_btn.pack(side=tk.RIGHT)
    Tooltip(start_btn, "Запустить сортировку (Ctrl+Enter)")

    def refresh_rollback_btn():
        p = _entry_get(path_entry, PATH_PLACEHOLDER)
        if p and os.path.isdir(p) and _rollback_backup_path(p).exists():
            rollback_btn.configure(state=tk.NORMAL)
        else:
            rollback_btn.configure(state=tk.DISABLED)

    # PROGRESS + STATUS
    prog_row = tk.Frame(root, bg=BG)
    prog_row.pack(fill=tk.X, padx=16, pady=(10, 8))

    progress = ttk.Progressbar(prog_row, mode="indeterminate")
    progress.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 12))

    status_var = tk.StringVar(value="Готов")
    status_label = tk.Label(prog_row, textvariable=status_var,
                            bg=BG, fg=MUTED, font=("Segoe UI", 10))
    status_label.pack(side=tk.LEFT)

    # NOTEBOOK
    notebook = ttk.Notebook(root)
    notebook.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 6))

    # TAB: LOG
    log_tab = tk.Frame(notebook, bg=BG)
    notebook.add(log_tab, text="  Журнал  ")

    log_toolbar = tk.Frame(log_tab, bg=BG)
    log_toolbar.pack(fill=tk.X, pady=(8, 4), padx=4)

    def log_save():
        p = filedialog.asksaveasfilename(
            title="Сохранить журнал",
            defaultextension=".log",
            filetypes=[("Log files", "*.log"), ("Text", "*.txt")],
        )
        if not p:
            return
        try:
            with open(p, "w", encoding="utf-8") as f:
                f.write(log_widget.get("1.0", tk.END))
            status_base["text"] = f"Журнал сохранён: {p}"
            status_var.set(status_base["text"])
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))

    def log_clear():
        log_widget.configure(state=tk.NORMAL)
        log_widget.delete("1.0", tk.END)
        log_widget.configure(state=tk.DISABLED)

    btn_log_save = ttk.Button(log_toolbar, text="💾 Сохранить", command=log_save)
    btn_log_save.pack(side=tk.RIGHT, padx=(6, 0))
    btn_log_clear = ttk.Button(log_toolbar, text="🗑 Очистить", command=log_clear)
    btn_log_clear.pack(side=tk.RIGHT)
    Tooltip(btn_log_clear, "Очистить журнал (Ctrl+L)")

    log_frame = tk.Frame(log_tab, bg=BORDER)
    log_frame.pack(fill=tk.BOTH, expand=True, padx=4, pady=(0, 8))
    log_widget = ScrolledText(
        log_frame, bg="#0a0d12", fg=FG, insertbackground=FG,
        font=FONT_MONO, wrap=tk.WORD, state=tk.DISABLED,
        relief="flat", borderwidth=0, padx=10, pady=8,
    )
    log_widget.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)
    log_widget.tag_configure("err",   foreground=DANGER)
    log_widget.tag_configure("warn",  foreground=WARN)
    log_widget.tag_configure("ok",    foreground=SUCCESS)
    log_widget.tag_configure("head",  foreground="#75beff",
                             font=("Consolas", 10, "bold"))
    log_widget.tag_configure("muted", foreground=SUBTLE)

    # TAB: PLAN
    plan_tab = tk.Frame(notebook, bg=BG)
    notebook.add(plan_tab, text="  План  ")

    plan_toolbar = tk.Frame(plan_tab, bg=BG)
    plan_toolbar.pack(fill=tk.X, pady=(8, 4), padx=4)

    tk.Label(plan_toolbar, text="🔎", bg=BG, fg=MUTED,
             font=("Segoe UI Emoji", 11)).pack(side=tk.LEFT, padx=(0, 4))

    plan_filter_var = tk.StringVar()
    plan_filter_entry = ttk.Entry(plan_toolbar, textvariable=plan_filter_var,
                                   font=FONT_UI)
    plan_filter_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
    plan_filter_var.trace_add("write", lambda *_: render_plan())

    plan_count_var = tk.StringVar(value="0 файлов")
    tk.Label(plan_toolbar, textvariable=plan_count_var,
             bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(0, 10))

    def refresh_plan():
        state["plan_data"] = []
        np_path = DIRECTORY_AGENT_DIR / "new_paths.json"
        if not np_path.exists():
            render_plan()
            return
        try:
            data = json.loads(np_path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                render_plan()
                return
            for i, p in enumerate(data, 1):
                if not isinstance(p, str):
                    continue
                parts = p.split("/")
                folder = "/".join(parts[:-1])
                fname = parts[-1] if parts else p
                state["plan_data"].append((i, folder, fname, p))
        except Exception:
            pass
        render_plan()

    def render_plan():
        tree.delete(*tree.get_children())
        data = list(state["plan_data"])
        flt = plan_filter_var.get().strip().lower()
        if flt:
            data = [r for r in data if flt in r[3].lower()]

        col = state["plan_sort_col"]
        rev = state["plan_sort_rev"]
        idx_map = {"num": 0, "folder": 1, "file": 2, "full": 3}
        ci = idx_map.get(col, 0)
        data.sort(key=lambda r: (r[ci].lower() if isinstance(r[ci], str) else r[ci]),
                  reverse=rev)

        for row_i, (num, folder, fname, full) in enumerate(data):
            top = folder.split("/")[0] if folder else ""
            tags = []
            if row_i % 2 == 1:
                tags.append("odd")
            if top in ("Other", "Unsorted"):
                tags.append("warnrow")
            tree.insert("", tk.END, values=(num, folder, fname, full), tags=tags)

        total = len(state["plan_data"])
        shown = len(data)
        if flt:
            plan_count_var.set(f"{shown} из {total}")
        else:
            plan_count_var.set(f"{total} файлов")
        try:
            notebook.tab(plan_tab, text=f"  План · {total}  ")
        except Exception:
            pass

    def sort_by(col):
        if state["plan_sort_col"] == col:
            state["plan_sort_rev"] = not state["plan_sort_rev"]
        else:
            state["plan_sort_col"] = col
            state["plan_sort_rev"] = False
        render_plan()

    def start_apply_plan():
        if state["running"]:
            return
        directory = _entry_get(path_entry, PATH_PLACEHOLDER)
        if not directory or not os.path.isdir(directory):
            messagebox.showwarning("Нет папки", "Выберите папку.")
            return
        np = DIRECTORY_AGENT_DIR / "new_paths.json"
        if not np.exists():
            messagebox.showwarning(
                "Нет плана",
                "new_paths.json не найден. Сначала запустите сортировку "
                "(Предпросмотр или Реальная) или доработку.",
            )
            return
        try:
            data = json.loads(np.read_text(encoding="utf-8"))
            n = len(data) if isinstance(data, list) else 0
        except Exception:
            n = 0
        if n == 0:
            messagebox.showwarning("Пустой план", "new_paths.json пуст — "
                                                  "нечего применять.")
            return

        directory = os.path.abspath(directory)
        state["last_dir"] = directory

        cmd = [sys.executable, "-u", str(Path(__file__).resolve()),
               "--apply-plan", directory]
        header = [
            "",
            "=" * 60,
            f"[GUI] ПРИМЕНЕНИЕ ПЛАНА к {directory}",
            f"[GUI] Путей в плане: {n}",
            "=" * 60,
        ]
        _save_settings()
        launch_worker(cmd, {}, header, kind="apply-plan", dry=False)

    btn_apply_plan = ttk.Button(plan_toolbar, text="▶  Применить план",
                                 command=start_apply_plan)
    btn_apply_plan.pack(side=tk.RIGHT, padx=(0, 6))
    Tooltip(btn_apply_plan,
            "Переместить файлы согласно new_paths.json и удалить папки из "
            "folders_to_delete.json. Используйте после «Предпросмотра» или "
            "«Доработки».")

    btn_plan_refresh = ttk.Button(plan_toolbar, text="🔄  Обновить",
                                   command=refresh_plan)
    btn_plan_refresh.pack(side=tk.RIGHT)
    Tooltip(btn_plan_refresh, "Перечитать new_paths.json (F5)")

    plan_frame = tk.Frame(plan_tab, bg=BORDER)
    plan_frame.pack(fill=tk.BOTH, expand=True, padx=4, pady=(0, 8))
    plan_inner = tk.Frame(plan_frame, bg=PANEL)
    plan_inner.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)

    cols = ("num", "folder", "file", "full")
    tree = ttk.Treeview(plan_inner, columns=cols, show="headings", selectmode="browse")
    tree.heading("num",    text="#",                  command=lambda: sort_by("num"))
    tree.heading("folder", text="Папка (категория)",  command=lambda: sort_by("folder"))
    tree.heading("file",   text="Файл",               command=lambda: sort_by("file"))
    tree.heading("full",   text="Полный путь",        command=lambda: sort_by("full"))
    tree.column("num",    width=55,  anchor="center", stretch=False)
    tree.column("folder", width=320, anchor="w")
    tree.column("file",   width=240, anchor="w")
    tree.column("full",   width=440, anchor="w")

    vsb = ttk.Scrollbar(plan_inner, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=vsb.set)
    tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    vsb.pack(side=tk.RIGHT, fill=tk.Y)

    tree.tag_configure("odd", background="#12161c")
    tree.tag_configure("warnrow", foreground=WARN)

    def on_tree_double_click(_e):
        sel = tree.selection()
        if not sel:
            return
        vals = tree.item(sel[0], "values")
        if len(vals) >= 4:
            full = vals[3]
            root.clipboard_clear()
            root.clipboard_append(full)
            status_base["text"] = f"Путь скопирован: {full}"
            if not state["running"]:
                status_var.set(status_base["text"])

    tree.bind("<Double-1>", on_tree_double_click)

    # TAB: REFINE
    refine_tab = tk.Frame(notebook, bg=BG)
    notebook.add(refine_tab, text="  Доработка  ")

    refine_info = tk.Frame(refine_tab, bg=BG)
    refine_info.pack(fill=tk.X, pady=(8, 4), padx=4)
    tk.Label(
        refine_info,
        text="Инструкция применяется к текущему new_paths.json без перезапуска агентов. "
             "После — перейдите во вкладку «План» и нажмите «Применить план».",
        bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w", justify=tk.LEFT,
    ).pack(fill=tk.X)

    refine_field_frame = tk.Frame(refine_tab, bg=BORDER)
    refine_field_frame.pack(fill=tk.X, padx=4, pady=(0, 8))
    refine_text = tk.Text(
        refine_field_frame, height=5, bg=INPUT_BG, fg=FG,
        insertbackground=FG, font=FONT_MONO, wrap=tk.WORD,
        relief="flat", borderwidth=0, padx=10, pady=8,
    )
    refine_text.pack(fill=tk.X, padx=1, pady=1)
    _text_attach(refine_text, REFINE_PLACEHOLDER)

    refine_btns = tk.Frame(refine_tab, bg=BG)
    refine_btns.pack(fill=tk.X, padx=4, pady=(0, 8))

    def start_refine():
        if state["running"]:
            return
        instruction = _text_get(refine_text, REFINE_PLACEHOLDER)
        if not instruction:
            messagebox.showwarning(
                "Пустая инструкция",
                "Введите, что изменить в плане.",
            )
            return
        directory = _entry_get(path_entry, PATH_PLACEHOLDER)
        if not directory or not os.path.isdir(directory):
            messagebox.showwarning("Нет папки", "Выберите папку.")
            return
        if not (DIRECTORY_AGENT_DIR / "new_paths.json").exists():
            messagebox.showwarning(
                "Нет плана",
                "new_paths.json не найден. Сначала запустите сортировку "
                "(Предпросмотр или Реальная), чтобы получить план.",
            )
            return
        directory = os.path.abspath(directory)
        state["last_dir"] = directory

        cmd = [sys.executable, "-u", str(Path(__file__).resolve()),
               "--refine", directory]
        env_extra = {"SORTER_REFINE_PROMPT": instruction}
        header = [
            "",
            "=" * 60,
            f"[GUI] ДОРАБОТКА плана: {directory}",
            f"[GUI] Инструкция: {instruction[:120]}",
            "=" * 60,
        ]
        _save_settings()
        launch_worker(cmd, env_extra, header, kind="refine", dry=False)

    def restore_plan_before_refine():
        if state["running"]:
            return
        np = DIRECTORY_AGENT_DIR / "new_paths.json"
        backup = DIRECTORY_AGENT_DIR / "new_paths.before_refine.json"
        if not backup.exists():
            messagebox.showinfo(
                "Откат доработки",
                "Backup плана (new_paths.before_refine.json) не найден — "
                "доработка ещё не запускалась.",
            )
            return
        if not messagebox.askyesno(
            "Откат доработки",
            "Вернуть new_paths.json к состоянию ДО последней доработки?",
        ):
            return
        try:
            shutil.copyfile(backup, np)
            ftd = DIRECTORY_AGENT_DIR / "folders_to_delete.json"
            if ftd.exists():
                try:
                    ftd.unlink()
                except Exception:
                    pass
            refresh_plan()
            log_append("[GUI] new_paths.json восстановлен из new_paths.before_refine.json")
            status_base["text"] = "План восстановлен из backup"
            if not state["running"]:
                status_var.set(status_base["text"])
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))

    btn_refine = ttk.Button(refine_btns, text="↻  Доработать план",
                             style="Accent.TButton", command=start_refine)
    btn_refine.pack(side=tk.LEFT)
    Tooltip(btn_refine,
            "LLM применит инструкцию к new_paths.json (с сохранением backup)")

    btn_refine_undo = ttk.Button(refine_btns, text="↺  Отменить доработку",
                                  command=restore_plan_before_refine)
    btn_refine_undo.pack(side=tk.LEFT, padx=(8, 0))
    Tooltip(btn_refine_undo,
            "Вернуть new_paths.json к состоянию до последней доработки")

    btn_refine_clear = ttk.Button(refine_btns, text="Очистить инструкцию",
                                   command=lambda: _text_set(
                                       refine_text, REFINE_PLACEHOLDER, ""))
    btn_refine_clear.pack(side=tk.RIGHT)

    refine_hint = tk.Label(
        refine_tab,
        text="Примеры: «объедини Algorithms/Math в Algorithms» · "
             "«переименуй Nature/AutumnScene → Nature/Autumn» · "
             "«перенеси все .h в Technology/Programming/C» · "
             "«убери пустую папку Sets» · «раскидай файлы C по подпапкам»",
        bg=BG, fg=SUBTLE, font=("Segoe UI", 9),
        anchor="w", justify=tk.LEFT,
    )
    refine_hint.pack(fill=tk.X, padx=4, pady=(4, 0))

    # TAB: DIAGNOSTICS
    diag_tab = tk.Frame(notebook, bg=BG)
    notebook.add(diag_tab, text="  Диагностика  ")

    badges_row = tk.Frame(diag_tab, bg=BG)
    badges_row.pack(fill=tk.X, pady=(10, 6), padx=4)

    def make_badge(parent, icon, label):
        b = tk.Frame(parent, bg=CHIP_BG,
                     highlightthickness=1, highlightbackground=CHIP_BORDER)
        tk.Label(b, text=icon, bg=CHIP_BG, fg=MUTED,
                 font=("Segoe UI Emoji", 11)).pack(side=tk.LEFT, padx=(10, 6), pady=6)
        txt = tk.Label(b, text=label, bg=CHIP_BG, fg=FG, font=FONT_UI_BOLD)
        txt.pack(side=tk.LEFT, padx=(0, 12), pady=6)
        b.pack(side=tk.LEFT, padx=(0, 8))
        return b, txt

    badge_prompts_f, badge_prompts_t = make_badge(badges_row, "📄", "Промпты ?")
    badge_agents_f,  badge_agents_t  = make_badge(badges_row, "🤖", "Агенты ?")
    badge_ollama_f,  badge_ollama_t  = make_badge(badges_row, "🦙", "Ollama ?")
    badge_models_f,  badge_models_t  = make_badge(badges_row, "📦", "Модели ?")

    def set_badge(frame, label_widget, text, ok):
        if ok is True:
            frame.configure(highlightbackground="#2e5c3a")
            label_widget.configure(text=text, fg=SUCCESS)
        elif ok is False:
            frame.configure(highlightbackground="#5a2b2b")
            label_widget.configure(text=text, fg=DANGER)
        else:
            frame.configure(highlightbackground=CHIP_BORDER)
            label_widget.configure(text=text, fg=MUTED)

    diag_frame = tk.Frame(diag_tab, bg=BORDER)
    diag_frame.pack(fill=tk.BOTH, expand=True, padx=4, pady=(0, 6))
    diag_text = ScrolledText(
        diag_frame, bg="#0a0d12", fg=FG, font=FONT_MONO,
        wrap=tk.WORD, state=tk.DISABLED, relief="flat", padx=10, pady=8,
    )
    diag_text.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)
    diag_text.tag_configure("err",  foreground=DANGER)
    diag_text.tag_configure("ok",   foreground=SUCCESS)
    diag_text.tag_configure("warn", foreground=WARN)
    diag_text.tag_configure("head", foreground="#75beff",
                            font=("Consolas", 10, "bold"))

    diag_btns = tk.Frame(diag_tab, bg=BG)
    diag_btns.pack(fill=tk.X, padx=4, pady=(0, 8))

    def diag_write(text, tag=None):
        diag_text.configure(state=tk.NORMAL)
        diag_text.insert(tk.END, text + "\n", tag or ())
        diag_text.see(tk.END)
        diag_text.configure(state=tk.DISABLED)

    def diag_copy():
        root.clipboard_clear()
        root.clipboard_append(diag_text.get("1.0", tk.END))
        status_base["text"] = "Отчёт диагностики скопирован в буфер"
        if not state["running"]:
            status_var.set(status_base["text"])

    btn_diag_copy = ttk.Button(diag_btns, text="📋  Копировать отчёт",
                                command=diag_copy)
    btn_diag_copy.pack(side=tk.RIGHT, padx=(8, 0))
    diag_refresh_btn = ttk.Button(diag_btns, text="🔍  Проверить окружение")
    diag_refresh_btn.pack(side=tk.LEFT)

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
            "refine_tree_prompt.txt",
        ]
        diag_write("=== Файлы промптов ===", "head")
        prompts_ok = True
        for fn in required_prompts:
            p = DIRECTORY_AGENT_DIR / fn
            exists = p.exists()
            if not exists and fn != "refine_tree_prompt.txt":
                prompts_ok = False
            diag_write(f"  {'✓' if exists else '✗'} {fn}",
                       "ok" if exists else "warn")
        state["prompts_ok"] = prompts_ok
        set_badge(badge_prompts_f, badge_prompts_t,
                  f"Промпты {'✓' if prompts_ok else '✗'}", prompts_ok)
        diag_write("")

        diag_write("=== Импорт src.agent.graph ===", "head")
        agents_ok = None
        try:
            import src.agent.graph as g
            loaded = getattr(g, "AGENTS_LOADED", None)
            agents_ok = bool(loaded)
            diag_write(f"  AGENTS_LOADED = {loaded}", "ok" if agents_ok else "err")
            if getattr(g, "IMPORT_ERROR", None):
                diag_write(f"  IMPORT_ERROR = {g.IMPORT_ERROR!r}", "err")
            diag_write(f"  OLLAMA_MODEL = {getattr(g, 'OLLAMA_MODEL', '?')}")
            diag_write(f"  OLLAMA_BASE_URL = {getattr(g, 'OLLAMA_BASE_URL', '?')}")
        except Exception as e:
            diag_write(f"  Ошибка импорта: {e}", "err")
            agents_ok = False
        state["agents_ok"] = agents_ok
        set_badge(badge_agents_f, badge_agents_t,
                  f"Агенты {'✓' if agents_ok else '✗'}", agents_ok)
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
             [("Teg_analyse", "Teg_analyse(directory, preferences, folder_context)"),
              ("refine_tree_by_prompt", "refine_tree_by_prompt(directory, instruction)")]),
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
        ollama_ok = False
        models_list = []
        try:
            with urllib.request.urlopen(base.rstrip("/") + "/api/tags", timeout=2) as r:
                data = json.loads(r.read().decode("utf-8", errors="replace"))
                models_list = [m.get("name", "") for m in data.get("models", [])]
            ollama_ok = True
            diag_write(f"  ✓ Сервер доступен: {base}", "ok")
            diag_write(f"  Модели: {', '.join(models_list) if models_list else '(пусто)'}")
        except Exception as e:
            diag_write(f"  ✗ Сервер недоступен ({base}): {e}", "err")
            diag_write("  Убедитесь, что выполнен `ollama serve`.", "warn")

        state["ollama_ok"] = ollama_ok
        set_badge(badge_ollama_f, badge_ollama_t,
                  f"Ollama {'✓' if ollama_ok else '✗'}", ollama_ok)

        models_ok = ollama_ok
        if ollama_ok:
            for req in ("qwen2.5:7b", "qwen2.5vl:7b"):
                present = any(req in m or m.startswith(req.split(":")[0])
                              for m in models_list)
                diag_write(f"  {'✓' if present else '✗'} {req}",
                           "ok" if present else "warn")
                if not present:
                    models_ok = False
        state["models_ok"] = models_ok
        set_badge(badge_models_f, badge_models_t,
                  f"Модели {'✓' if models_ok else '✗'}", models_ok)

        update_status_bar()

    diag_refresh_btn.configure(command=run_diagnostics)

    # STATUS BAR
    statusbar = tk.Frame(root, bg=PANEL, height=28)
    statusbar.pack(fill=tk.X, side=tk.BOTTOM)
    statusbar.pack_propagate(False)
    tk.Frame(statusbar, bg=BORDER, height=1).pack(fill=tk.X, side=tk.TOP)

    sb_mode = tk.Label(statusbar, text="Режим: Реальная", bg=PANEL,
                       fg=MUTED, font=("Segoe UI", 9))
    sb_mode.pack(side=tk.LEFT, padx=(14, 10))

    tk.Label(statusbar, text="·", bg=PANEL, fg=SUBTLE,
             font=("Segoe UI", 9)).pack(side=tk.LEFT)

    sb_ollama = tk.Label(statusbar, text="● Ollama: ?", bg=PANEL,
                         fg=MUTED, font=("Segoe UI", 9))
    sb_ollama.pack(side=tk.LEFT, padx=10)

    tk.Label(statusbar, text="·", bg=PANEL, fg=SUBTLE,
             font=("Segoe UI", 9)).pack(side=tk.LEFT)

    sb_proj = tk.Label(statusbar, text=f"Проект: {PROJECT_ROOT.name}",
                       bg=PANEL, fg=MUTED, font=("Segoe UI", 9))
    sb_proj.pack(side=tk.LEFT, padx=10)

    sb_path = tk.Label(statusbar, text="", bg=PANEL, fg=SUBTLE,
                       font=("Segoe UI", 9))
    sb_path.pack(side=tk.RIGHT, padx=14)

    def update_status_bar(*_):
        m = "Реальная" if mode_var.get() == "real" else "Предпросмотр"
        sb_mode.configure(text=f"Режим: {m}")
        o = state.get("ollama_ok")
        if o is True:
            sb_ollama.configure(text="● Ollama: online", fg=SUCCESS)
        elif o is False:
            sb_ollama.configure(text="● Ollama: offline", fg=DANGER)
        else:
            sb_ollama.configure(text="● Ollama: ?", fg=MUTED)
        p = _entry_get(path_entry, PATH_PLACEHOLDER)
        sb_path.configure(text=(p if p else ""))

    mode_var.trace_add("write", update_status_bar)
    path_var.trace_add("write", update_status_bar)

    # LOG
    def log_append(line: str):
        log_widget.configure(state=tk.NORMAL)
        lower = line.lower()
        tag = None
        if ("ошибка" in lower or "error" in lower
                or "traceback" in lower or "fail" in lower):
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

    # RUN CONTROL
    def start_spinner():
        def tick():
            if not state["running"]:
                return
            frame = spinner_frames[spin_idx["i"] % len(spinner_frames)]
            spin_idx["i"] += 1
            status_var.set(f"{frame}  {status_base['text']}")
            root.after(120, tick)
        tick()

    def set_running(flag: bool):
        state["running"] = flag
        if flag:
            start_btn.configure(state=tk.DISABLED)
            stop_btn.configure(state=tk.NORMAL)
            rollback_btn.configure(state=tk.DISABLED)
            btn_refine.configure(state=tk.DISABLED)
            btn_refine_undo.configure(state=tk.DISABLED)
            btn_apply_plan.configure(state=tk.DISABLED)
            progress.start(10)
            status_base["text"] = "Выполняется… (LLM может работать несколько минут)"
            status_label.configure(fg="#75beff")
            start_spinner()
        else:
            start_btn.configure(state=tk.NORMAL)
            stop_btn.configure(state=tk.DISABLED)
            btn_refine.configure(state=tk.NORMAL)
            btn_refine_undo.configure(state=tk.NORMAL)
            btn_apply_plan.configure(state=tk.NORMAL)
            progress.stop()
            status_label.configure(fg=MUTED)
            status_var.set(status_base["text"])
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

    def launch_worker(cmd, env_extra, header_lines, kind="sort", dry=False):
        if state["running"]:
            return
        for line in header_lines:
            log_append(line)

        try:
            notebook.select(log_tab)
        except Exception:
            pass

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
                root.after(0, finish_run, rc, kind, dry)

        threading.Thread(target=reader, daemon=True).start()

    def finish_run(rc: int, kind: str, dry: bool):
        state["proc"] = None
        if rc == 0:
            if kind == "rollback":
                status_base["text"] = "Откат выполнен"
            elif kind == "apply-plan":
                status_base["text"] = "План применён (подробности в журнале)"
            elif kind == "refine":
                status_base["text"] = "Доработка применена — проверьте вкладку План"
            else:
                status_base["text"] = (
                    "Завершено успешно (dry-run)" if dry
                    else "Готов — файлы отсортированы")
        else:
            if kind == "apply-plan":
                status_base["text"] = "Ошибка применения плана — см. журнал"
            elif kind == "refine":
                status_base["text"] = "Ошибка доработки — см. журнал"
            elif kind == "rollback":
                status_base["text"] = "Ошибка отката — см. журнал"
            else:
                status_base["text"] = f"Процесс завершился с кодом {rc}"
        set_running(False)
        log_append("")
        if rc == 0:
            if kind == "rollback":
                log_append("[GUI] ✓ Откат выполнен")
            elif kind == "apply-plan":
                log_append("[GUI] ✓ План применён")
            elif kind == "refine":
                log_append("[GUI] ✓ Доработка применена к new_paths.json")
            else:
                log_append(f"[GUI] ✓ Завершено успешно{' (dry-run)' if dry else ''}")
        else:
            log_append(f"[GUI] ✗ Процесс завершился с кодом {rc}")
        refresh_plan()
        refresh_chips()
        refresh_rollback_btn()
        update_status_bar()

    def start_sort():
        if state["running"]:
            return
        directory = _entry_get(path_entry, PATH_PLACEHOLDER)
        if not directory or not os.path.isdir(directory):
            messagebox.showwarning("Нет папки",
                                   "Выберите существующую папку.")
            return

        refined_backup = DIRECTORY_AGENT_DIR / "new_paths.before_refine.json"
        if refined_backup.exists() and mode_var.get() == "real":
            if not messagebox.askyesno(
                "Перезапись доработанного плана",
                "Вы уже дорабатывали план (есть new_paths.before_refine.json). "
                "«Реальная сортировка» запустит агентов с нуля и перезапишет "
                "new_paths.json — доработка будет потеряна.\n\n"
                "Если хотите применить доработанный план БЕЗ перезапуска "
                "агентов, откройте вкладку «План» и нажмите «Применить план».\n\n"
                "Всё равно запустить полную сортировку?",
            ):
                return

        directory = os.path.abspath(directory)
        dry = mode_var.get() == "dry"
        prefs = _text_get(prefs_text, PREF_PLACEHOLDER)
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

        _save_settings()
        launch_worker(cmd, env_extra, header, kind="sort", dry=dry)

    def start_rollback():
        if state["running"]:
            return
        p = _entry_get(path_entry, PATH_PLACEHOLDER)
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
        launch_worker(cmd, {}, header, kind="rollback", dry=False)

    start_btn.configure(command=start_sort)
    stop_btn.configure(command=stop_process)
    rollback_btn.configure(command=start_rollback)

    # HOTKEYS & CLOSE
    root.bind_all("<Control-o>", lambda e: browse())
    root.bind_all("<Control-O>", lambda e: browse())
    root.bind_all("<Control-Return>", lambda e: start_sort())
    root.bind_all("<F5>", lambda e: refresh_plan())
    root.bind_all("<Control-l>", lambda e: log_clear())
    root.bind_all("<Control-L>", lambda e: log_clear())
    path_entry.bind("<Return>", lambda e: start_sort())

    def on_close():
        if state["running"]:
            if not messagebox.askokcancel(
                "Процесс выполняется",
                "Операция ещё идёт. Остановить процесс и выйти?",
            ):
                return
            stop_process()
        _save_settings()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)

    # INITIAL STATE
    settings = _load_settings()
    if settings:
        _entry_set(path_var, PATH_PLACEHOLDER, settings.get("path", ""))
        _text_set(prefs_text, PREF_PLACEHOLDER, settings.get("prefs", ""))
        _text_set(refine_text, REFINE_PLACEHOLDER, settings.get("refine", ""))
        m = settings.get("mode", "real")
        if m in ("real", "dry"):
            set_mode(m)
        geo = settings.get("geometry")
        if geo:
            try:
                root.geometry(geo)
            except Exception:
                pass

    update_prefs_count()
    refresh_chips()
    refresh_plan()
    refresh_rollback_btn()
    update_status_bar()

    root.after(180, run_diagnostics)

    if len(sys.argv) > 1 and not sys.argv[1].startswith("--"):
        candidate = sys.argv[1]
        if os.path.isdir(candidate):
            path_var.set(os.path.abspath(candidate))

    root.mainloop()


# ════════════════════════════════════════════════════════════════════
#  Entry point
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

    if "--refine" in sys.argv:
        idx = sys.argv.index("--refine")
        if idx + 1 < len(sys.argv):
            sys.exit(run_refine_worker(sys.argv[idx + 1]))
        print("Usage: gui.py --refine <directory>  (SORTER_REFINE_PROMPT env)", file=sys.stderr)
        sys.exit(2)

    if "--apply-plan" in sys.argv:
        idx = sys.argv.index("--apply-plan")
        if idx + 1 < len(sys.argv):
            sys.exit(run_apply_plan_worker(sys.argv[idx + 1]))
        print("Usage: gui.py --apply-plan <directory>", file=sys.stderr)
        sys.exit(2)

    run_gui()