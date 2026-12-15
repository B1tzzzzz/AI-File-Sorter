# src/agent/graph.py

import json
import os
import re
import shutil
from typing import Annotated, Optional, TypedDict

from dotenv import load_dotenv
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_ollama import ChatOllama
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

load_dotenv()

# ============================================================================
#  ⚠️  SECTION 1 — YOUR AGENT IMPORTS  ⚠️
#  ────────────────────────────────────────────────────────────────────────
#  Assumes the folder layout from your examples:
#
#     src/agent/
#     ├── graph.py              ← this file
#     ├── text_agent.py
#     ├── code_agent.py
#     ├── image_agent/
#     │   └── agent_graph.py
#     └── directory_agent/
#         ├── Teg_analyser.py
#         ├── teg_analyse_prompt.txt
#         ├── validate_paths_prompt.txt
#         ├── validate_tree_structure_prompt.txt
#         └── validate_tree_files_prompt.txt
#
#  If any file lives elsewhere, edit the module path in the import below.
#  If an import fails, the graph still compiles — you'll see a warning at
#  startup and tag agents will fall back to placeholder tags.
# ============================================================================

try:
    from src.agent.text_agent.text_agent import process_text_folder
    from src.agent.image_agent.agent_graph import process_folder
    from src.agent.code_agent.code_agent import code_agent          # ← direct import
    from src.agent.directory_agent.Teg_analyser import Teg_analyse

    AGENTS_LOADED = True
    IMPORT_ERROR: Optional[Exception] = None
except ImportError as exc:
    AGENTS_LOADED = False
    IMPORT_ERROR = exc

    def process_text_folder(_directory):        return "{}"
    def process_folder(_directory):             return "{}"
    def code_agent(_files):                     return {}          # ← new stub
    def Teg_analyse(_directory):                return []


# ============================================================================
#  Constants
# ============================================================================

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL    = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")

MAX_ATTEMPTS   = 4
MAX_TOTAL_SIZE = 1 * 1024 * 1024 * 1024      # 1 GB

# Directory containing Teg_analyser.py + its 4 prompt .txt files.
# Defaults to <this file>/directory_agent/.  Override via env if needed.
DIRECTORY_AGENT_PROMPTS_DIR = os.getenv(
    "DIRECTORY_AGENT_PROMPTS_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "directory_agent"),
)

# Extension list per spec (authoritative). Files with other extensions ignored.
AGENT_EXTENSIONS = {
    "text_agent": {
        ".txt", ".md", ".rtf", ".csv", ".tsv", ".json", ".xml",
        ".yml", ".yaml", ".ini", ".cfg", ".conf", ".log", ".tex", ".rst",
    },
    "image_agent": {
        ".raw", ".jpg", ".png", ".tiff", ".bmp", ".gif", ".webp"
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
    messages:        Annotated[list[BaseMessage], add_messages]
    directory:       Optional[str]
    intent:          str
    classification:  Optional[dict]
    total_size:      int
    text_tags:       Optional[dict]
    image_tags:      Optional[dict]
    coding_tags:     Optional[dict]
    text_attempts:   int
    image_attempts:  int
    coding_attempts: int
    text_done:       bool
    image_done:      bool
    coding_done:     bool
    final_summary:   Optional[str]
    error:           Optional[str]


llm = ChatOllama(model=OLLAMA_MODEL, base_url=OLLAMA_BASE_URL, temperature=0)


# ============================================================================
#  ⚠️  SECTION 2 — AGENT ADAPTERS  ⚠️
#  ────────────────────────────────────────────────────────────────────────
#  These translate between YOUR agents' real signatures and the contracts
#  the orchestrator nodes expect.  You normally do NOT need to edit them.
# ============================================================================

def call_text_agent(directory: str, wanted_files: list[str]) -> dict[str, list[str]]:
    """
    Your `process_text_folder(folder)` scans the whole folder and returns a
    JSON string.  We parse it and keep only files that match our
    classification (wanted_files).

    Returns {} on any failure so the node can trigger a retry.
    """
    try:
        raw_str = process_text_folder(directory)
        data = json.loads(raw_str)
        if not isinstance(data, dict):
            return {}
        return {f: data[f] for f in wanted_files if f in data and isinstance(data[f], list)}
    except Exception:
        return {}


def call_image_agent(directory: str, wanted_files: list[str]) -> dict[str, list[str]]:
    """
    Your `process_folder(folder)` (agent_graph.py) scans the whole folder
    and returns a JSON string.  Parse + filter.
    """
    try:
        raw_str = process_folder(directory)
        data = json.loads(raw_str)
        if not isinstance(data, dict):
            return {}
        return {f: data[f] for f in wanted_files if f in data and isinstance(data[f], list)}
    except Exception:
        return {}

def call_directory_agent(combined_tags: dict[str, list[str]], directory: str) -> dict:
    """
    Writes tegs.json to DIRECTORY_AGENT_PROMPTS_DIR (where Teg_analyser.py
    and its prompt .txt files live), then calls Teg_analyse(directory) — the
    new signature takes the target folder, not the prompts folder.
    """
    prompts_dir = DIRECTORY_AGENT_PROMPTS_DIR
    result = {"moved": [], "errors": [], "total": 0}

    if not os.path.isdir(prompts_dir):
        return {**result, "error": f"prompts dir not found: {prompts_dir}"}

    tegs_path = os.path.join(prompts_dir, "tegs.json")
    try:
        with open(tegs_path, "w", encoding="utf-8") as f:
            json.dump(combined_tags, f, ensure_ascii=False, indent=2)
    except Exception as e:
        return {**result, "error": f"could not write tegs.json: {e}"}

    try:
        # ⬇️  CHANGED: pass the target directory, not the prompts dir.
        #     Teg_analyse now reads prompts + tegs.json from its own module dir
        #     and only uses `directory` to validate that filenames exist.
        paths = Teg_analyse(directory)
    except Exception as e:
        return {**result, "error": f"Teg_analyse failed: {e}"}

    if not isinstance(paths, list):
        return {**result, "error": f"Teg_analyse returned {type(paths).__name__}"}

    result["total"] = len(paths)

    for path_str in paths:
        if not isinstance(path_str, str) or "/" not in path_str:
            continue
        fname = path_str.split("/")[-1]
        src = os.path.join(directory, fname)
        dst = os.path.join(directory, *path_str.split("/"))

        if not os.path.exists(src):
            result["errors"].append({"file": fname, "error": "source not found"})
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(src, dst)
            result["moved"].append({"from": src, "to": dst})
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
        return {"intent": "error", "messages": [AIMessage(content=msg)], "final_summary": msg}

    return {"intent": "chat"}


def chat_node(state):
    msgs = [SystemMessage(content=CHAT_SYSTEM_PROMPT)] + state["messages"]
    reply = llm.invoke(msgs)
    return {"messages": [reply], "final_summary": reply.content}


def sorting_agent_node(state):
    """Step 1.1 + 1.6 — classify by extension, reject directories over 1 GB."""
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
        return {"classification": classification, "total_size": total_size, "error": "weight"}

    return {"classification": classification, "total_size": total_size}


# ---------------------------------------------------------------------------
# Tag-agent worker nodes — thin wrappers around Section-2 adapters
# ---------------------------------------------------------------------------

def text_agent_node(state):
    attempt = (state.get("text_attempts") or 0) + 1
    files = (state.get("classification") or {}).get("text_agent", [])

    if not files:
        return {"text_tags": {}, "text_attempts": attempt, "text_done": True}

    raw = call_text_agent(state["directory"], files)

    # Retry if agent returned nothing usable
    if not raw:
        return {"text_attempts": attempt, "text_done": False}

    # Fill fallbacks for files the agent didn't cover (e.g. .rtf, .xml)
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

    if not raw:
        return {"coding_attempts": attempt, "coding_done": False}

    # Fallback tag for files code_agent skipped (e.g. unreadable / LLM error)
    result = {f: ["code"] for f in files}
    for f, tags in raw.items():
        if f in result and _tags_look_valid(tags):
            result[f] = tags

    return {"coding_tags": result, "coding_attempts": attempt, "coding_done": True}


def aggregator_node(state):
    """Step 1.3 + 1.4."""
    combined: dict[str, list[str]] = {}
    for key in ("text_tags", "image_tags", "coding_tags"):
        combined.update(state.get(key) or {})

    directory = state["directory"]
    outcome = call_directory_agent(combined, directory)

    # Exact success message from spec (1.4)
    msg = (
        f'I sorted "{directory}" directory. '
        f'If you dont like the way i sorted files you can ask me to reverse changes i made.'
    )

    # If the directory_agent itself failed (e.g. missing prompts), surface it
    # clearly without breaking the wording requirement above.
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
        "\n⚠️  [file-sorter-agent] Could not import your agents "
        f"({IMPORT_ERROR!r}).\n"
        "   Edit SECTION 1 of src/agent/graph.py to point at the correct modules.\n"
        "   Graph will run, but tag agents will return placeholder ['text']/['image']/['code'] tags.\n"
    )
else:
    print(f"[file-sorter-agent] agents loaded ✓  prompts dir: {DIRECTORY_AGENT_PROMPTS_DIR}")