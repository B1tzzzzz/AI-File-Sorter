import os
import sys
import json
import re
from pathlib import Path
import ollama

if sys.platform.startswith('win'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except AttributeError:
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

MODEL_NAME = "qwen2.5:7b"
INDEX_FILE_NAME = "code_index.json"

# Agent-owned files (index, scratch) live HERE — the module's own
# directory.  The target folder the user is sorting is never touched
# by this module except for reading the files it is given.
CODE_AGENT_DIR = Path(__file__).resolve().parent

# Extension → language label for the LLM prompt.
# NOT a filter: the orchestrator (graph.py: AGENT_EXTENSIONS["coding_agent"])
# decides what files reach `code_agent()`.  This dict only exists so the
# LLM prompt can say "this is a python file" / "this is a C++ file".
EXTENSION_TO_LANGUAGE = {
    '.py':  'python',
    '.c':   'c',
    '.cpp': 'c++',
    '.cc':  'c++',
    '.cxx': 'c++',
    '.h':   'c/c++ header',
    '.hpp': 'c++ header',
}

MIN_FILE_LEN = 50
MAX_FILE_LEN = 6000

SYSTEM_PROMPT = (
    "You are an expert in competitive programming and algorithm analysis. "
    "Your task is to analyze the source code and return ONLY a comma-separated list of specific technical tags in English (lowercase). "
    "Follow these rules strictly:\n"
    "1. ALGORITHMS & DATA STRUCTURES: Identify specific named algorithms or structures (e.g., fenwick tree, 3d fenwick, aho–corasick, dijkstra, trie, segment tree, binary search, dynamic programming).\n"
    "2. DOMAIN: Include the problem domain (e.g., string algorithm, array algorithm, graph theory, math, geometry, sport programming).\n"
    "3. SPECIFICITY: Be as specific as possible. Instead of just 'data structure', use 'fenwick tree'. Instead of 'math', use 'number theory' if applicable.\n"
    "4. FORMAT: Return only the tags, separated by commas. No explanations, no quotes, no extra text. DO NOT include the programming language in the tags — it will be added automatically.\n"
    "\n"
    "Examples:\n"
    "- For a file with Aho-Corasick: aho–corasick algorithm, string algorithm, trie, sport programming\n"
    "- For a file with 3D prefix sums/Fenwick: 3d fenwick, fenwick tree, array algorithm, data structures, sport programming\n"
    "- For a Python sorting script: sorting algorithm, array algorithm, sort"
)


def detect_language(file_path: str):
    """Language label for the LLM prompt, or None if the extension is unknown."""
    ext = os.path.splitext(file_path)[1].lower()
    return EXTENSION_TO_LANGUAGE.get(ext)


def read_code_file(file_path: str) -> str:
    try:
        for encoding in ['utf-8', 'cp1251', 'ascii', 'latin-1']:
            try:
                with open(file_path, 'r', encoding=encoding) as file:
                    return file.read()
            except UnicodeDecodeError:
                continue
        return "ERROR: Could not read file in any supported encoding."
    except FileNotFoundError:
        return f"ERROR: File not found at '{file_path}'."
    except Exception as e:
        return f"ERROR reading file: {e}"


def parse_tags(raw_answer: str, language: str) -> list:
    tags = raw_answer.strip().lower()
    tags = re.sub(r'[^a-z0-9,\s\-–+]', '', tags)
    tags = re.sub(r'\s*,\s*', ',', tags)
    tags = re.sub(r'\s+', ' ', tags).strip()
    tags = tags.strip(', ')

    tag_list = [t.strip() for t in tags.split(',') if t.strip()]
    language_aliases = {'c', 'c++', 'python', 'c/c++', 'c/c++ header', 'c++ header', 'cpp'}
    tag_list = [t for t in tag_list if t not in language_aliases]
    tag_list.insert(0, language)
    return tag_list


def analyze_code(file_content: str, language: str) -> list:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"Analyze the following {language} source code and return specific technical tags:\n\n"
            f"```\n{file_content}\n```"
        )}
    ]
    try:
        response = ollama.chat(model=MODEL_NAME, messages=messages, stream=False)
        raw_answer = response['message']['content']
        return parse_tags(raw_answer, language)
    except Exception as e:
        return [f"Error: {e}"]


def load_index() -> dict:
    """Read code_index.json from CODE_AGENT_DIR."""
    index_path = CODE_AGENT_DIR / INDEX_FILE_NAME
    if index_path.exists():
        try:
            with open(index_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_index(index_data: dict) -> None:
    """Write code_index.json to CODE_AGENT_DIR."""
    index_path = CODE_AGENT_DIR / INDEX_FILE_NAME
    try:
        with open(index_path, 'w', encoding='utf-8') as f:
            json.dump(index_data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"  [warn] failed to save index: {e}")


def code_agent(files: list[str]) -> dict[str, list[str]]:
    """
    Analyze the given code files and return their tags.

    Parameters
    ----------
    files : list[str]
        Paths (absolute or relative) to files to analyze.  Extension
        filtering is the caller's responsibility — the orchestrator
        uses ``graph.AGENT_EXTENSIONS["coding_agent"]`` to build this
        list.

    Returns
    -------
    dict[str, list[str]]
        ``{basename: [language, tag1, tag2, ...]}`` for every file that
        was successfully analyzed.  Unsupported / unreadable / too
        short / too big / LLM-error files are silently skipped.

    Side effects
    ------------
    Writes ``code_index.json`` in ``CODE_AGENT_DIR`` (the module's own
    directory).  Never touches the target folder — that keeps the
    directory being sorted free of the orchestrator's scratch files.
    """
    if not files:
        return {}

    index_data = load_index()
    result: dict[str, list[str]] = {}

    for i, file_path in enumerate(files, 1):
        fname = os.path.basename(file_path)
        print(f"\n[{i}/{len(files)}] {fname}", flush=True)

        language = detect_language(file_path)
        if language is None:
            print(f"  [skip] unsupported extension: "
                  f"{os.path.splitext(fname)[1] or '(none)'}")
            continue

        content = read_code_file(file_path).strip()
        if content.startswith("ERROR"):
            print(f"  [error] {content}")
            continue
        if len(content) < MIN_FILE_LEN:
            print(f"  [skip] too short (< {MIN_FILE_LEN} chars)")
            continue
        if len(content) > MAX_FILE_LEN:
            print(f"  [skip] too big (> {MAX_FILE_LEN} chars)")
            continue

        tags = analyze_code(content, language)
        if tags and isinstance(tags[0], str) and tags[0].startswith("Error"):
            print(f"  [error] {tags[0]}")
            continue

        print(f"  tags: {tags}")
        result[fname] = tags
        index_data[fname] = tags
        save_index(index_data)

    return result


# ---------------------------------------------------------------------------
# CLI entry point — scans a folder (or CWD) and analyzes every file whose
# extension is in EXTENSION_TO_LANGUAGE.  For the orchestrator use-case the
# scan is done by graph.py, not here.
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    try:
        ollama.list()
    except Exception:
        print("ERROR: could not connect to Ollama")
        sys.exit(1)

    target = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    if not os.path.isdir(target):
        print(f"ERROR: not a directory: {target}")
        sys.exit(1)

    exts = set(EXTENSION_TO_LANGUAGE.keys())
    files = sorted(
        entry.path
        for entry in os.scandir(target)
        if entry.is_file()
        and os.path.splitext(entry.name)[1].lower() in exts
    )

    if not files:
        print(f"No code files found in {target}")
        sys.exit(0)

    print(f"Found {len(files)} code file(s) in {target}")
    print(f"Index will be saved to: {CODE_AGENT_DIR / INDEX_FILE_NAME}\n")
    result = code_agent(files)
    print(f"\nAnalyzed: {len(result)}/{len(files)}")