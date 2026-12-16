import os
import sys
import json
import re
from pathlib import Path
import ollama

# ── Windows: UTF-8 stdout/stderr ──────────────────────────────────────
# Под pythonw.exe (GUI запущен без консоли) sys.stdout / sys.stderr
# могут быть None. Тогда обращение к sys.stdout.buffer падает с
# 'NoneType' object has no attribute 'buffer'. Оборачиваем в проверки.
if sys.platform.startswith('win'):
    import io as _io
    if sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except AttributeError:
            try:
                sys.stdout = _io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
            except Exception:
                pass
    else:
        try:
            sys.stdout = open(os.devnull, 'w', encoding='utf-8')
        except Exception:
            pass

    if sys.stderr is not None:
        try:
            sys.stderr.reconfigure(encoding='utf-8')
        except AttributeError:
            try:
                sys.stderr = _io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')
            except Exception:
                pass
    else:
        try:
            sys.stderr = open(os.devnull, 'w', encoding='utf-8')
        except Exception:
            pass

MODEL_NAME = "qwen2.5:7b"
INDEX_FILE_NAME = "code_index.json"

# Agent-owned files (index, scratch) live HERE — the module's own
# directory. The target folder the user is sorting is never touched
# by this module except for reading the files it is given.
CODE_AGENT_DIR = Path(__file__).resolve().parent

# Extension → language label for the LLM prompt.
# NOT a filter: the orchestrator (graph.py: AGENT_EXTENSIONS["coding_agent"])
# decides what files reach `code_agent()`. This dict only exists so the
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


def _strip_markdown(text: str) -> str:
    """Убирает markdown-обёртки и пробует распарсить JSON, если модель вернула его."""
    if not text:
        return ""
    text = text.strip()

    # ```lang\n...\n```
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", text)
        text = re.sub(r"\n?```\s*$", "", text)

    # JSON-объект {"tags": [...]} — иногда модель всё же возвращает его
    if text.lstrip().startswith("{"):
        try:
            obj = json.loads(text)
            tags = obj.get("tags")
            if isinstance(tags, list):
                return ", ".join(str(t) for t in tags)
        except Exception:
            pass

    # JSON-массив ["tag1", "tag2"]
    if text.lstrip().startswith("["):
        try:
            arr = json.loads(text)
            if isinstance(arr, list):
                return ", ".join(str(t) for t in arr)
        except Exception:
            pass

    # **bold**, `code`
    text = text.replace("`", "").replace("**", "")
    return text.strip()


def analyze_code(file_content: str, language: str) -> list:
    """Отправляет код в локальную LLM, возвращает список тегов."""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"File language: {language}\n\nSource code:\n{file_content}"},
    ]
    try:
        response = ollama.chat(
            model=MODEL_NAME,
            messages=messages,
            options={"temperature": 0.1},
            keep_alive="1h",
        )
        raw = ""
        try:
            raw = response["message"]["content"] or ""
        except Exception:
            raw = str(response)

        cleaned = _strip_markdown(raw)
        tags = parse_tags(cleaned, language)
        return tags
    except Exception as e:
        print(f"[code_agent] LLM error: {e}", flush=True)
        return ["error"]


# ─────────────────────────────────────────────────────────────
#  Index persistence (module dir, not CWD, not target folder)
# ─────────────────────────────────────────────────────────────
def load_index() -> dict:
    path = CODE_AGENT_DIR / INDEX_FILE_NAME
    if path.exists():
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_index(data: dict) -> None:
    path = CODE_AGENT_DIR / INDEX_FILE_NAME
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[code_agent] warn: failed to save index: {e}", flush=True)


# ─────────────────────────────────────────────────────────────
#  Public API — the orchestrator calls this
# ─────────────────────────────────────────────────────────────
def code_agent(files: list[str]) -> dict[str, list[str]]:
    """
    Analyze the given source-code files and return their tags.

    Parameters
    ----------
    files : list[str]
        Paths to source files. Extension filtering is the caller's
        responsibility (graph.py uses AGENT_EXTENSIONS["coding_agent"]),
        но мы также пропускаем файлы с неизвестным расширением.

    Returns
    -------
    dict[str, list[str]]
        {basename: [language, tag1, tag2, ...]} — первый элемент
        всегда язык, определённый детерминированно по расширению.

    Side effects
    ------------
    Инкрементально пишет code_index.json в CODE_AGENT_DIR после
    каждого успешно обработанного файла (устойчивость к прерыванию).
    """
    if not files:
        return {}

    index = load_index()
    output: dict[str, list[str]] = {}

    for file_path in files:
        filename = os.path.basename(file_path)
        language = detect_language(file_path)

        if language is None:
            print(f"[code_agent] skip {filename}: unsupported extension",
                  flush=True)
            continue

        content = read_code_file(file_path)
        if content.startswith("ERROR:"):
            print(f"[code_agent] skip {filename}: {content}", flush=True)
            continue

        length = len(content)
        if length < MIN_FILE_LEN:
            print(f"[code_agent] skip {filename}: too short ({length} < {MIN_FILE_LEN})",
                  flush=True)
            continue
        if length > MAX_FILE_LEN:
            print(f"[code_agent] warn {filename}: truncated to {MAX_FILE_LEN} chars",
                  flush=True)
            content = content[:MAX_FILE_LEN]

        print(f"[code_agent] analyzing {filename} ({language})...", flush=True)
        tags = analyze_code(content, language)

        if not tags or tags == ["error"]:
            print(f"[code_agent] fail {filename}", flush=True)
            continue

        output[filename] = tags
        index[filename] = tags
        _save_index(index)  # incremental, crash-safe

    return output


def process_code_folder(folder_path: str) -> str:
    """
    Совместимость со старым API и для standalone-запуска.
    Сканирует папку, обрабатывает все поддерживаемые файлы,
    возвращает JSON-строку.
    """
    exts = tuple(EXTENSION_TO_LANGUAGE.keys())
    files = []
    for f in os.listdir(folder_path):
        if f.lower().endswith(exts):
            files.append(os.path.join(folder_path, f))
    result = code_agent(files)
    return json.dumps(result, ensure_ascii=False, indent=2)


# ─────────────────────────────────────────────────────────────
#  CLI entry point
# ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    if len(sys.argv) < 2:
        folder = CODE_AGENT_DIR / "code_tests"
        if not folder.exists():
            folder.mkdir(exist_ok=True)
            print(f"Created folder {folder}. Put source files there!")
    else:
        folder = sys.argv[1]
        if not os.path.isdir(folder):
            print(f"ERROR: not a directory: {folder}")
            sys.exit(1)

    exts = tuple(EXTENSION_TO_LANGUAGE.keys())
    files = [
        os.path.join(folder, f)
        for f in os.listdir(folder)
        if f.lower().endswith(exts)
    ]

    if not files:
        print(f"No code files found in {folder}")
        sys.exit(0)

    print(f"Found {len(files)} file(s) in {folder}")
    print(f"Index will be saved to: {CODE_AGENT_DIR / INDEX_FILE_NAME}\n")

    result = code_agent(files)
    print(f"\nAnalyzed: {len(result)}/{len(files)}")
    print(json.dumps(result, ensure_ascii=False, indent=2))