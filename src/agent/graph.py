# src/agent/graph.py

import os
import json
import re
import time
import shutil
import hashlib
from typing import Annotated, Optional, TypedDict

from dotenv import load_dotenv
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_ollama import ChatOllama
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

load_dotenv()


# ============================================================================
#  SECTION 1 — IMPORTS (совместимость нового и старого API агентов)
# ============================================================================

_IMPORT_ERRORS: list[str] = []

try:
    from src.agent.image_agent.agent_graph import image_agent
except Exception as _e:
    image_agent = None
    _IMPORT_ERRORS.append(f"image_agent: {_e}")

try:
    from src.agent.image_agent.agent_graph import process_folder as _image_process_folder_legacy
except Exception:
    _image_process_folder_legacy = None

try:
    from src.agent.text_agent.text_agent import text_agent
except Exception:
    text_agent = None

try:
    from src.agent.text_agent.text_agent import process_text_folder as _text_process_folder_legacy
except Exception:
    _text_process_folder_legacy = None

if text_agent is None and _text_process_folder_legacy is None:
    _IMPORT_ERRORS.append(
        "text_agent: нет ни text_agent(files), ни process_text_folder(dir)"
    )

try:
    from src.agent.code_agent.code_agent import code_agent
except Exception as _e:
    code_agent = None
    _IMPORT_ERRORS.append(f"code_agent: {_e}")

try:
    from src.agent.directory_agent.Teg_analyser import Teg_analyse
except Exception as _e:
    Teg_analyse = None
    _IMPORT_ERRORS.append(f"Teg_analyse: {_e}")


def _stub_files_agent(_files):                       return {}
def _stub_folder_agent(_directory):                  return {}
def _stub_teg(_directory, _prefs="", _ctx=""):       return []

if image_agent is None and _image_process_folder_legacy is None:
    image_agent = _stub_files_agent
if text_agent is None and _text_process_folder_legacy is None:
    text_agent = _stub_files_agent
if code_agent is None:
    code_agent = _stub_files_agent
if Teg_analyse is None:
    Teg_analyse = _stub_teg

AGENTS_LOADED = not _IMPORT_ERRORS
IMPORT_ERROR: Optional[Exception] = (
    Exception("; ".join(_IMPORT_ERRORS)) if _IMPORT_ERRORS else None
)


# ============================================================================
#  Constants
# ============================================================================

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL    = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")

MAX_ATTEMPTS   = 4
MAX_TOTAL_SIZE = 1 * 1024 * 1024 * 1024      # 1 GB

DIRECTORY_AGENT_PROMPTS_DIR = os.getenv(
    "DIRECTORY_AGENT_PROMPTS_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "directory_agent"),
)

ROLLBACK_DIR = os.path.join(DIRECTORY_AGENT_PROMPTS_DIR, "rollback")

AGENT_EXTENSIONS = {
    "text_agent": {
        ".txt", ".md", ".rtf", ".csv", ".tsv", ".json", ".xml",
        ".yml", ".yaml", ".ini", ".cfg", ".conf", ".log", ".tex", ".rst",
    },
    "image_agent": {
        ".raw", ".jpg", ".jpeg", ".jfif", ".png", ".tiff",
        ".bmp", ".gif", ".webp",
    },
    "coding_agent": {
        ".cpp", ".c", ".py",
    },
}

CHAT_SYSTEM_PROMPT = """\
You are an AI agent that can sort files in the selected directory.

You MUST answer ONLY the questions described below. For ANY other question
you MUST reply with exactly this sentence (no extra text):

"I can't answer on your question. However, you can give me the path to the directory and i will sort the files in it!"

--- Allowed topics ---
1. GENERAL PURPOSE
   "I am an AI agent that can sort your files in the selected directory."
2. SPECIFICS
   2.1 File types:
       "I can sort:
        - text files (.txt, .docx)
        - script files (.cpp, .c, .py)
        - images (.png, .jpeg, .bpm)"
   2.2 Rename option:
       "By default I rename files in the directory.
        I can keep the names if you add the specific flag."
   2.3 Rollback option:
       "I can rollback previous changes. if you don't like it."
--- Rules ---
- Answer the fallback sentence for any off-topic question.
- Do NOT invent features, file types, flags, or capabilities.
"""


# ============================================================================
#  State
# ============================================================================

class State(TypedDict):
    messages:          Annotated[list[BaseMessage], add_messages]
    directory:         Optional[str]
    intent:            str
    classification:    Optional[dict]
    total_size:        int
    text_tags:         Optional[dict]
    image_tags:        Optional[dict]
    coding_tags:       Optional[dict]
    text_attempts:     int
    image_attempts:    int
    coding_attempts:   int
    text_done:         bool
    image_done:        bool
    coding_done:       bool
    final_summary:     Optional[str]
    error:             Optional[str]
    user_preferences:  Optional[str]


llm = ChatOllama(model=OLLAMA_MODEL, base_url=OLLAMA_BASE_URL, temperature=0)


# ============================================================================
#  SECTION 2 — ADAPTERS
# ============================================================================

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


def _safe_move(src: str, dst: str) -> str:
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


def _filter_raw(raw, wanted_files: list[str]) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[str]] = {}
    for f in wanted_files:
        tags = raw.get(f)
        if not isinstance(tags, list) or not tags:
            continue
        if tags == ["error"]:
            continue
        out[f] = tags
    return out


def _backup_path(directory: str) -> str:
    h = hashlib.md5(os.path.abspath(directory).encode("utf-8")).hexdigest()[:12]
    return os.path.join(ROLLBACK_DIR, f"{h}.json")


def _save_backup(directory: str, moved: list) -> None:
    if not moved:
        return
    try:
        os.makedirs(ROLLBACK_DIR, exist_ok=True)
        data = {
            "directory": os.path.abspath(directory),
            "timestamp": time.time(),
            "moved": moved,
        }
        with open(_backup_path(directory), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[backup] warn: {e}", flush=True)


def _folder_context(directory: str) -> str:
    return os.path.basename(os.path.normpath(os.path.abspath(directory)))


def _strip_self_folder(parts: list[str], folder_ctx: str) -> list[str]:
    """
    Защита: если LLM вернул путь, начинающийся с имени корневой папки
    (например, target_dir='cpp', path='cpp/Technology/...' или 'cpp/x.txt'),
    срезаем этот сегмент.
    """
    if not folder_ctx or not parts:
        return parts
    if parts[0].lower() == folder_ctx.lower():
        return parts[1:]
    return parts


def call_text_agent(directory: str, wanted_files: list[str]) -> dict[str, list[str]]:
    if not wanted_files:
        return {}
    full_paths = [os.path.join(directory, f) for f in wanted_files]

    if text_agent is not None:
        try:
            return _filter_raw(text_agent(full_paths), wanted_files)
        except Exception:
            pass

    if _text_process_folder_legacy is not None:
        try:
            raw = _text_process_folder_legacy(directory)
            data = json.loads(raw) if isinstance(raw, str) else raw
            return _filter_raw(data, wanted_files)
        except Exception:
            pass

    return {}


def call_image_agent(directory: str, wanted_files: list[str]) -> dict[str, list[str]]:
    if not wanted_files:
        return {}
    full_paths = [os.path.join(directory, f) for f in wanted_files]

    if image_agent is not None:
        try:
            return _filter_raw(image_agent(full_paths), wanted_files)
        except Exception:
            pass

    if _image_process_folder_legacy is not None:
        try:
            raw = _image_process_folder_legacy(directory)
            data = json.loads(raw) if isinstance(raw, str) else raw
            return _filter_raw(data, wanted_files)
        except Exception:
            pass

    return {}


def call_directory_agent(combined_tags: dict[str, list[str]],
                         directory: str,
                         preferences: str = "") -> dict:
    prompts_dir = DIRECTORY_AGENT_PROMPTS_DIR
    result = {"moved": [], "errors": [], "total": 0}

    if not os.path.isdir(prompts_dir):
        return {**result, "error": f"prompts dir not found: {prompts_dir}"}

    tegs_path = os.path.join(prompts_dir, "tegs.json")
    try:
        os.makedirs(prompts_dir, exist_ok=True)
        with open(tegs_path, "w", encoding="utf-8") as f:
            json.dump(combined_tags, f, ensure_ascii=False, indent=2)
    except Exception as e:
        return {**result, "error": f"could not write tegs.json: {e}"}

    folder_ctx = _folder_context(directory)

    # Пробуем новый API (Teg_analyse с folder_context), затем старый.
    paths = None
    try:
        paths = Teg_analyse(directory, preferences, folder_ctx)
    except TypeError:
        try:
            paths = Teg_analyse(directory, preferences)
        except TypeError:
            paths = Teg_analyse(directory)
    except Exception as e:
        return {**result, "error": f"Teg_analyse failed: {e}"}

    if not isinstance(paths, list):
        return {**result, "error": f"Teg_analyse returned {type(paths).__name__}"}

    result["total"] = len(paths)

    for path_str in paths:
        if not isinstance(path_str, str) or "/" not in path_str:
            continue
        parts = [p for p in path_str.replace("\\", "/").split("/") if p]
        parts = _strip_self_folder(parts, folder_ctx)
        if len(parts) < 2:
            result["errors"].append({"path": path_str,
                                     "error": "empty after stripping self-folder"})
            continue
        fname = parts[-1]
        src = os.path.join(directory, fname)
        dst = os.path.join(directory, *parts)

        if not _exists(src):
            result["errors"].append({"file": fname, "error": "source not found"})
            continue
        try:
            final_dst = _safe_move(src, dst)
            result["moved"].append({"from": src, "to": final_dst})
            _save_backup(directory, result["moved"])
        except Exception as e:
            result["errors"].append({"file": fname, "error": str(e)})

    return result


# ============================================================================
#  Helpers
# ============================================================================

def _last_user_text(messages):
    for m in reversed(messages):
        if isinstance(m, HumanMessage):
            return m.content if isinstance(m.content, str) else str(m.content)
    return ""


def _looks_like_path(s: str) -> bool:
    return (
        bool(re.match(r"^[A-Za-z]:[\\/]", s))
        or s.startswith("/")
        or s.startswith("./")
        or s.startswith("../")
    )


def _find_path_like(text: str) -> Optional[str]:
    for m in re.finditer(r"""["']([^"']+)["']""", text):
        c = m.group(1).strip()
        if _looks_like_path(c):
            return c
    m = re.search(r"[A-Za-z]:[\\/][^,;|\"'\r\n]*", text)
    if m:
        return m.group(0).rstrip(" .,;:")
    m = re.search(r"(?<![\w/])/(?:[\w.\-]+/)+[\w.\-]+/?", text)
    if m:
        return m.group(0)
    return None


def _resolve_path(raw: str) -> Optional[str]:
    expanded = os.path.expanduser(raw.strip())
    if os.path.isdir(expanded):
        return expanded
    parts = expanded.split()
    for i in range(len(parts) - 1, 0, -1):
        candidate = " ".join(parts[:i])
        if os.path.isdir(candidate):
            return candidate
    return None


def _is_rollback_intent(text: str) -> bool:
    return bool(re.search(
        r"\b(rollback|roll\s*back|undo|revert|restore|reverse)\b",
        text, re.IGNORECASE,
    ))


def _is_english_tag(tag: str) -> bool:
    return all(ord(c) < 128 for c in tag)


def _tags_look_valid(tags) -> bool:
    if not isinstance(tags, list) or not tags:
        return False
    return all(isinstance(t, str) and t.strip() and _is_english_tag(t) for t in tags)


# ============================================================================
#  Nodes
# ============================================================================

def orchestrator_node(state):
    text = _last_user_text(state["messages"])

    if _is_rollback_intent(text):
        raw = _find_path_like(text)
        directory = _resolve_path(raw) if raw else None
        return {"intent": "rollback", "directory": directory}

    raw = _find_path_like(text)
    if raw:
        resolved = _resolve_path(raw)
        if resolved:
            return {"intent": "sort", "directory": resolved}
        msg = f"❌ The path `{raw}` does not exist or is not a directory."
        return {"intent": "error", "messages": [AIMessage(content=msg)],
                "final_summary": msg}

    return {"intent": "chat"}


def chat_node(state):
    msgs = [SystemMessage(content=CHAT_SYSTEM_PROMPT)] + state["messages"]
    reply = llm.invoke(msgs)
    return {"messages": [reply], "final_summary": reply.content}


def sorting_agent_node(state):
    directory = state["directory"]
    classification = {name: [] for name in AGENT_EXTENSIONS}
    total_size = 0

    for entry in sorted(os.listdir(directory)):
        full = os.path.join(directory, entry)
        if not os.path.isfile(full):
            continue
        total_size += os.path.getsize(full)
        ext = os.path.splitext(entry)[1].lower()
        for agent_name, exts in AGENT_EXTENSIONS.items():
            if ext in exts:
                classification[agent_name].append(entry)
                break

    if total_size > MAX_TOTAL_SIZE:
        return {"classification": classification, "total_size": total_size,
                "error": "weight"}

    return {"classification": classification, "total_size": total_size}


def text_agent_node(state):
    attempt = (state.get("text_attempts") or 0) + 1
    files = (state.get("classification") or {}).get("text_agent", [])

    if not files:
        return {"text_tags": {}, "text_attempts": attempt, "text_done": True}

    raw = call_text_agent(state["directory"], files)
    if not raw:
        return {"text_attempts": attempt, "text_done": False}

    result = {f: ["text"] for f in files}
    for f, tags in raw.items():
        if f in result and _tags_look_valid(tags):
            result[f] = tags

    return {"text_tags": result, "text_attempts": attempt, "text_done": True}


def image_agent_node(state):
    attempt = (state.get("image_attempts") or 0) + 1
    files = (state.get("classification") or {}).get("image_agent", [])

    if not files:
        return {"image_tags": {}, "image_attempts": attempt, "image_done": True}

    raw = call_image_agent(state["directory"], files)
    if not raw:
        return {"image_attempts": attempt, "image_done": False}

    result = {f: ["image"] for f in files}
    for f, tags in raw.items():
        if f in result and _tags_look_valid(tags):
            result[f] = tags

    return {"image_tags": result, "image_attempts": attempt, "image_done": True}


def coding_agent_node(state):
    attempt = (state.get("coding_attempts") or 0) + 1
    files = (state.get("classification") or {}).get("coding_agent", [])

    if not files:
        return {"coding_tags": {}, "coding_attempts": attempt, "coding_done": True}

    full_paths = [os.path.join(state["directory"], f) for f in files]
    try:
        raw = code_agent(full_paths)
    except Exception:
        raw = {}

    raw = _filter_raw(raw, files)
    if not raw:
        return {"coding_attempts": attempt, "coding_done": False}

    result = {f: ["code"] for f in files}
    for f, tags in raw.items():
        if f in result and _tags_look_valid(tags):
            result[f] = tags

    return {"coding_tags": result, "coding_attempts": attempt, "coding_done": True}


def aggregator_node(state):
    combined: dict[str, list[str]] = {}
    for key in ("text_tags", "image_tags", "coding_tags"):
        combined.update(state.get(key) or {})

    directory = state["directory"]
    prefs = state.get("user_preferences") or ""
    outcome = call_directory_agent(combined, directory, prefs)

    msg = (
        f'I sorted "{directory}" directory. '
        f'If you dont like the way i sorted files you can ask me to reverse changes i made.'
    )

    if isinstance(outcome, dict) and outcome.get("error"):
        msg += f'\n\n⚠️ directory_agent error: {outcome["error"]}'

    return {"messages": [AIMessage(content=msg)], "final_summary": msg}


def failure_node(state):
    msg = (
        f'I failed to to sort "{state["directory"]}" directory. '
        f'Maybe something is wrong with files in this directory. '
        f'Try to give me another directory.'
    )
    return {"messages": [AIMessage(content=msg)], "final_summary": msg}


def weight_error_node(state):
    msg = (
        f'I failed to to sort "{state["directory"]}" directory. '
        f'Try to give me directory that contains less files or split the given '
        f'folder on several folders.'
    )
    return {"messages": [AIMessage(content=msg)], "final_summary": msg}


def rollback_node(state):
    msg = (
        "Rollback is not yet implemented. "
        "Extend the directory_agent to record operations so rollback can undo them."
    )
    return {"messages": [AIMessage(content=msg)], "final_summary": msg}


# ============================================================================
#  Routing
# ============================================================================

def route_from_orchestrator(state):
    intent = state.get("intent", "chat")
    if intent == "sort":
        return "sorting_agent"
    if intent == "rollback":
        return "rollback"
    if intent == "error":
        return END
    return "chat"


def route_from_sorting(state):
    if state.get("error") == "weight":
        return "weight_error"
    return "text_agent"


def route_after_text(state):
    if state.get("text_done"):
        return "image_agent"
    if (state.get("text_attempts") or 0) >= MAX_ATTEMPTS:
        return "failure"
    return "text_agent"


def route_after_image(state):
    if state.get("image_done"):
        return "coding_agent"
    if (state.get("image_attempts") or 0) >= MAX_ATTEMPTS:
        return "failure"
    return "image_agent"


def route_after_coding(state):
    if state.get("coding_done"):
        return "aggregator"
    if (state.get("coding_attempts") or 0) >= MAX_ATTEMPTS:
        return "failure"
    return "coding_agent"


# ============================================================================
#  Graph
# ============================================================================

builder = StateGraph(State)
builder.add_node("orchestrator",  orchestrator_node)
builder.add_node("chat",          chat_node)
builder.add_node("sorting_agent", sorting_agent_node)
builder.add_node("text_agent",    text_agent_node)
builder.add_node("image_agent",   image_agent_node)
builder.add_node("coding_agent",  coding_agent_node)
builder.add_node("aggregator",    aggregator_node)
builder.add_node("failure",       failure_node)
builder.add_node("weight_error",  weight_error_node)
builder.add_node("rollback",      rollback_node)

builder.add_edge(START, "orchestrator")
builder.add_conditional_edges(
    "orchestrator",
    route_from_orchestrator,
    {"chat": "chat", "sorting_agent": "sorting_agent",
     "rollback": "rollback", END: END},
)
builder.add_edge("chat", END)

builder.add_conditional_edges(
    "sorting_agent",
    route_from_sorting,
    {"weight_error": "weight_error", "text_agent": "text_agent"},
)

builder.add_conditional_edges(
    "text_agent",
    route_after_text,
    {"text_agent": "text_agent", "image_agent": "image_agent", "failure": "failure"},
)
builder.add_conditional_edges(
    "image_agent",
    route_after_image,
    {"image_agent": "image_agent", "coding_agent": "coding_agent", "failure": "failure"},
)
builder.add_conditional_edges(
    "coding_agent",
    route_after_coding,
    {"coding_agent": "coding_agent", "aggregator": "aggregator", "failure": "failure"},
)

builder.add_edge("aggregator",   END)
builder.add_edge("failure",      END)
builder.add_edge("weight_error", END)
builder.add_edge("rollback",     END)

graph = builder.compile()


# ============================================================================
#  Startup diagnostics
# ============================================================================
if not AGENTS_LOADED:
    print(
        "\n⚠️  [file-sorter-agent] Could not import some agents:\n"
        f"   {IMPORT_ERROR}\n"
        "   Проверьте SECTION 1 в src/agent/graph.py.\n"
    )
else:
    print(f"[file-sorter-agent] agents loaded ✓  prompts dir: {DIRECTORY_AGENT_PROMPTS_DIR}")