import os
from pathlib import Path
import re
import json
import time
from collections import Counter, defaultdict
from ollama import Client

PROMPTS_DIR = Path(__file__).resolve().parent
BATCH_SIZE = 15
TREE_FILE_BATCH = 8
MAX_FIX_ROUNDS = 2
MAX_TREE_ROUNDS = 3
CLIENT_TIMEOUT = 300.0
JSON_ARRAY_SCHEMA = {"type": "array", "items": {"type": "string"}}
JSON_OBJECT_SCHEMA = {"type": "object"}
DUP_PREFIX_LEN = 4
MAX_PARTS = 6
FOLDER_TOP_TAGS_N = 5

NUM_PREDICT_SORTER = 2500
NUM_PREDICT_STRUCT = 1500
NUM_PREDICT_FILES = 500
NUM_CTX = 4096


WHITELIST_ROOTS = {
    "Animals", "Art", "Business", "Construction", "Culture", "Documents",
    "Education", "Entertainment", "Food", "Games", "Geography", "Health",
    "History", "Language", "Literature", "Media", "Nature", "People",
    "Politics", "Science", "Technology", "Travel", "Urban", "Vehicles",
    "Work", "Other", "Unsorted",
}

BAD_ROOTS = {
    "sciencefiction": "Literature/ScienceFiction",
    "play": "Literature/Plays", "plays": "Literature/Plays",
    "novel": "Literature/Novels", "novels": "Literature/Novels",
    "ui": "Technology/UI", "ux": "Technology/UI",
    "web": "Technology/Web",
    "programming": "Technology/Programming",
    "cars": "Vehicles/Cars", "car": "Vehicles/Cars",
    "primates": "Animals/Primates",
    "birds": "Animals/Birds",
    "cats": "Animals/Cats",
    "wildlife": "Animals/Wildlife",
    "geology": "Nature/Geology",
    "nightsky": "Nature/NightSky",
    "landscape": "Nature/Landscape",
    "autumn": "Nature/Autumn",
    "cities": "Urban", "city": "Urban",
    "dictionary": "Language/Dictionary",
    "islam": "History/Islam",
    "fastfood": "Food/FastFood",
    "characters": "Art/Cartoons",
}

SYNONYMS = {
    "bird": {"owl", "eagle", "parrot", "sparrow", "duck", "swan", "penguin", "hawk", "falcon"},
    "cat": {"kitten", "feline"},
    "dog": {"puppy", "canine"},
    "primate": {"chimpanzee", "chimp", "monkey", "ape", "gorilla", "orangutan"},
    "wildlife": {"tiger", "lion", "leopard", "wolf", "wolves", "fox", "bear",
                 "deer", "squirrel", "elephant", "zebra", "giraffe"},
    "plant": {"flower", "tree", "grass", "leaf", "bloom"},
    "insect": {"bee", "ant", "butterfly", "fly", "mosquito"},
}


LANGUAGE_MAP = {
    ".c": "C", ".h": "C",
    ".cpp": "Cpp", ".cc": "Cpp", ".cxx": "Cpp", ".hpp": "Cpp",
    ".py": "Python", ".java": "Java",
    ".js": "JavaScript", ".ts": "TypeScript",
    ".rs": "Rust", ".go": "Go", ".rb": "Ruby",
    ".cs": "CSharp", ".php": "PHP",
    ".html": "HTML", ".css": "CSS",
}
CODE_EXTENSIONS = set(LANGUAGE_MAP.keys()) | {".sql", ".sh", ".bat", ".ps1"}


def _is_code_file(fname):
    return Path(fname).suffix.lower() in CODE_EXTENSIONS


def language_subfolder(fname):
    return LANGUAGE_MAP.get(Path(fname).suffix.lower())


def _sanitize_suggest(suggest):
    if not suggest:
        return suggest
    s = suggest.strip("/")
    if not s:
        return suggest
    parts = s.split("/")
    first_lower = parts[0].lower()
    if first_lower in BAD_ROOTS:
        replacement = BAD_ROOTS[first_lower]
        rest = "/".join(parts[1:])
        return f"{replacement}/{rest}" if rest else replacement
    if parts[0] not in WHITELIST_ROOTS:
        return ""
    return s


def _expand_tags(tags_lower):
    expanded = set(tags_lower)
    for tag in tags_lower:
        for canon, syns in SYNONYMS.items():
            if tag in syns:
                expanded.add(canon)
            if tag == canon:
                expanded.update(syns)
    return expanded


def _path_matches_tags(fname, target_folder, tegs):
    if _is_code_file(fname):
        return True
    tags = tegs.get(fname, [])
    if not tags:
        return True
    expanded = _expand_tags(set(t.lower() for t in tags))
    folder_words = re.findall(r'[A-Za-z]+', target_folder)
    for fw in folder_words:
        fw_lower = fw.lower()
        if fw_lower in expanded:
            return True
        for tag in expanded:
            if tag in fw_lower or fw_lower in tag:
                return True
    return False


def _dest_matches_top(fname, dest_folder):
    if not dest_folder:
        return False
    top = dest_folder.split("/")[0]
    if top not in WHITELIST_ROOTS:
        return False
    is_code = _is_code_file(fname)
    in_prog = dest_folder.startswith("Technology/Programming")
    if is_code and not in_prog:
        return False
    if not is_code and in_prog:
        return False
    return True


# ════════════════════════════════════════════════════════════════
#  Утилиты
# ════════════════════════════════════════════════════════════════
def _normalize_for_match(s):
    return "".join(c for c in s.lower() if c.isalnum() or c == ".")


def collapse_duplicate_folders(folders, prefix_len=DUP_PREFIX_LEN):
    out = []
    for f in folders:
        if out:
            prev, cur = out[-1].lower(), f.lower()
            if (len(prev) >= prefix_len and len(cur) >= prefix_len
                    and prev[:prefix_len] == cur[:prefix_len]):
                continue
        out.append(f)
    return out or ["Other"]


def validate_paths(paths, expected_files, tegs=None):
    if not isinstance(paths, list):
        return False, f"Not a list: {type(paths).__name__}"
    if len(paths) != len(expected_files):
        return False, f"Expected {len(expected_files)}, got {len(paths)}"
    seen = set()
    for p in paths:
        if not isinstance(p, str):
            return False, f"Non-string: {p!r}"
        if p.startswith(("/", "./", "../", "~")):
            return False, f"Absolute: {p!r}"
        parts = p.split("/")
        if len(parts) < 2:
            return False, f"No folder: {p!r}"
        if len(parts) > MAX_PARTS:
            return False, f"Too deep: {p!r}"
        if parts[0] not in WHITELIST_ROOTS:
            return False, f"Bad root: {parts[0]!r} not in whitelist"
        for folder in parts[:-1]:
            if " " in folder:
                return False, f"Space in folder: {folder!r}"
            if not re.fullmatch(r"[A-Za-z0-9_]+", folder):
                return False, f"Bad folder: {folder!r}"
        fn = parts[-1]
        if fn not in expected_files:
            return False, f"Unknown file: {fn!r}"
        if fn in seen:
            return False, f"Duplicate: {fn!r}"
        seen.add(fn)
        if parts[0] == "Unsorted" and tegs and tegs.get(fn):
            return False, f"Unsorted for tagged file: {fn!r}"
    missing = expected_files - seen
    if missing:
        return False, f"Missing: {sorted(missing)}"
    return True, ""


def _repair_batch(paths, expected_files):
    expected_list = list(expected_files)
    exact = {f: f for f in expected_list}
    fuzzy = {_normalize_for_match(f): f for f in expected_list}
    result = {}
    for p in paths or []:
        if not isinstance(p, str):
            continue
        p = p.strip().rstrip("/")
        if "/" not in p:
            continue
        parts = p.split("/")
        last = parts[-1]
        matched = exact.get(last) or fuzzy.get(_normalize_for_match(last))
        if matched is None or matched in result:
            continue
        folders = [re.sub(r"\s+", "", f) for f in parts[:-1] if f.strip()]
        folders = [re.sub(r'[\\/:*?"<>|]', "", f) or "Other" for f in folders]
        folders = collapse_duplicate_folders(folders)
        result[matched] = "/".join(folders + [matched])
    for f in expected_list:
        if f not in result:
            result[f] = f"Other/{f}"
    return result


def _safe_dump(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _timed_print(start, suffix=""):
    print(f" {time.time() - start:.1f}s{suffix}")


def _build_folder_stats(all_paths_map, tegs, top_n=FOLDER_TOP_TAGS_N):
    by_folder = defaultdict(list)
    for fname, path in all_paths_map.items():
        by_folder["/".join(path.split("/")[:-1])].append(fname)
    result = {}
    for folder, files in by_folder.items():
        if not folder:
            continue
        tag_counter = Counter()
        for f in files:
            for tag in tegs.get(f, []):
                tag_counter[tag.lower()] += 1
        result[folder] = {
            "count": len(files),
            "top_tags": [t for t, _ in tag_counter.most_common(top_n)],
        }
    return result


def _refine_programming_paths(all_paths_map, silent=False):
    moved = 0
    for fname, current in list(all_paths_map.items()):
        if not _is_code_file(fname):
            continue
        if current.startswith("Technology/Programming/"):
            continue
        lang = language_subfolder(fname) or "Other"
        new_path = f"Technology/Programming/{lang}/{fname}"
        all_paths_map[fname] = new_path
        moved += 1
        if not silent and moved <= 15:
            print(f"    refine {current} → {new_path}")
    if not silent:
        print(f"  [refine] переложено: {moved}")
    return moved


# ════════════════════════════════════════════════════════════════
#  Inline-overlay промптов
# ════════════════════════════════════════════════════════════════
def _build_prompt_overlay(user_preferences: str, folder_context: str) -> str:
    blocks: list[str] = []

    if folder_context:
        blocks.append(
            "\n\n━━━ КОНТЕКСТ ЦЕЛЕВОЙ ПАПКИ ━━━\n"
            f"Файлы лежат в директории с именем: {folder_context!r}.\n"
            f"СТРОГО ЗАПРЕЩЕНО использовать {folder_context!r} "
            "(в любом регистре) как сегмент пути — иначе получится "
            f"{folder_context}/{folder_context}/... и структура задублируется.\n"
            "Первый сегмент пути ОБЯЗАН быть из whitelist: "
            "Animals, Art, Business, Construction, Culture, Documents, Education, "
            "Entertainment, Food, Games, Geography, Health, History, Language, "
            "Literature, Media, Nature, People, Politics, Science, Technology, "
            "Travel, Urban, Vehicles, Work, Other, Unsorted.\n"
        )

    if user_preferences and user_preferences.strip():
        blocks.append(
            "\n\n━━━ ПРЕДПОЧТЕНИЯ ПОЛЬЗОВАТЕЛЯ — АБСОЛЮТНЫЙ ПРИОРИТЕТ ━━━\n"
            f"{user_preferences.strip()}\n"
            "Эти предпочтения ИМЕЮТ ПРИОРИТЕТ над общими правилами ниже. "
            "Игнорируй их ТОЛЬКО если они противоречат whitelist верхних категорий "
            "или формату (PascalCase, без пробелов, ≤5 уровней). "
            "Во всех остальных случаях — выполняй их буквально: "
            "если пользователь просит изменить категорию, правило, структуру "
            "или названия папок — сделай так, как он просит.\n"
        )

    blocks.append(
        "\n\n━━━ ТЕГИ — ИСТОЧНИК ПРАВДЫ ━━━\n"
        "Теги файла — главный и единственный ориентир для категории. "
        "Не ориентируйся на имя файла, не копируй массовую категорию батча, "
        "не сваливай файлы в общие папки. "
        "Если теги файла говорят 'landscape' — путь обязан содержать Landscape; "
        "если 'owl' — Birds (или Wildlife); если 'sorting algorithm' — Algorithms/Sorting; "
        "если 'hamburger' — Food/FastFood. "
        "Конкретные теги (название алгоритма, вид животного, жанр, блюдо) "
        "важнее общих слов вроде 'article', 'text', 'image', 'document'. "
        "Теги одного файла сильнее, чем теги соседей по батчу.\n"
    )

    return "".join(blocks)


# ════════════════════════════════════════════════════════════════
#  Агент 1
# ════════════════════════════════════════════════════════════════
def _ask_sorter(client, model, system_prompt, chunk):
    expected = set(chunk.keys())
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(chunk, ensure_ascii=False)},
    ]
    for attempt in range(1, 4):
        try:
            print(f"    [sorter] {attempt}", end="", flush=True)
            t0 = time.time()
            chunks = []
            for part in client.chat(
                model=model, messages=messages, format=JSON_ARRAY_SCHEMA,
                options={"temperature": 0.1 if attempt == 1 else 0.5,
                         "num_predict": NUM_PREDICT_SORTER,
                         "num_ctx": NUM_CTX, "repeat_penalty": 1.1},
                keep_alive="10m", stream=True,
            ):
                chunks.append(part["message"]["content"])
                print(".", end="", flush=True)
            content = "".join(chunks)
            _timed_print(t0)
        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f" ERROR: {e}")
            continue
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            messages += [
                {"role": "assistant", "content": content},
                {"role": "user", "content": "Не валидный JSON. Верни JSON-массив строк."}]
            continue
        if not isinstance(parsed, list):
            messages += [
                {"role": "assistant", "content": content},
                {"role": "user", "content": "Нужен МАССИВ строк."}]
            continue
        repaired = _repair_batch(parsed, expected)
        ok, err = validate_paths(list(repaired.values()), expected, chunk)
        if ok:
            return list(repaired.values())
        messages += [
            {"role": "assistant", "content": content},
            {"role": "user", "content": f"Не прошло: {err}. Верни массив строк."}]
    return [f"Other/{f}" for f in expected]


def _ask_sorter_fix(client, model, system_prompt, all_tags, problems):
    files = [p["file"] for p in problems if p["file"] in all_tags]
    if not files:
        return {}
    fix_payload = {
        "fix": [{"file": p["file"], "current": p.get("current", ""),
                 "reason": p.get("reason", ""), "suggest": p.get("suggest", "")}
                for p in problems if p["file"] in all_tags],
        "tags": {f: all_tags[f] for f in files},
    }
    expected = set(files)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(fix_payload, ensure_ascii=False)},
    ]
    print(f"    [sorter-fix] {len(files)}", end="", flush=True)
    try:
        t0 = time.time()
        chunks = []
        for part in client.chat(
            model=model, messages=messages, format=JSON_ARRAY_SCHEMA,
            options={"temperature": 0.2, "num_predict": NUM_PREDICT_SORTER,
                     "num_ctx": NUM_CTX},
            keep_alive="10m", stream=True,
        ):
            chunks.append(part["message"]["content"])
            print(".", end="", flush=True)
        content = "".join(chunks)
        _timed_print(t0)
    except KeyboardInterrupt:
        raise
    except Exception:
        return {}
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, list):
        return {}
    repaired = _repair_batch(parsed, expected)
    ok, _ = validate_paths(list(repaired.values()), expected, all_tags)
    return repaired if ok else {}


# ════════════════════════════════════════════════════════════════
#  Агент 2
# ════════════════════════════════════════════════════════════════
def _ask_validator(client, model, validator_prompt, tags, paths):
    payload = {"tags": tags, "paths": paths}
    messages = [
        {"role": "system", "content": validator_prompt},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    try:
        print(f"    [validator] {len(paths)}", end="", flush=True)
        t0 = time.time()
        chunks = []
        for part in client.chat(
            model=model, messages=messages, format=JSON_OBJECT_SCHEMA,
            options={"temperature": 0.1, "num_predict": 1200, "num_ctx": NUM_CTX},
            keep_alive="10m", stream=True,
        ):
            chunks.append(part["message"]["content"])
            print(".", end="", flush=True)
        content = "".join(chunks)
        _timed_print(t0)
    except KeyboardInterrupt:
        raise
    except Exception:
        return []
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, dict) or parsed.get("ok") is True:
        return []
    problems = parsed.get("problems", [])
    if not isinstance(problems, list):
        return []
    clean = []
    for p in problems:
        if not isinstance(p, dict):
            continue
        f = p.get("file")
        if f in tags and f in paths:
            clean.append({"file": f, "current": p.get("current", paths[f]),
                          "reason": p.get("reason", ""),
                          "suggest": _sanitize_suggest(p.get("suggest", ""))})
    return clean


def _sort_with_validation(client, model, sorter_prompt, validator_prompt, chunk):
    expected = set(chunk.keys())
    paths = _ask_sorter(client, model, sorter_prompt, chunk)
    paths_map = {p.split("/")[-1]: p for p in paths if p.split("/")[-1] in expected}
    for round_no in range(1, MAX_FIX_ROUNDS + 1):
        print(f"  ── validation round {round_no}/{MAX_FIX_ROUNDS} ──")
        problems = _ask_validator(client, model, validator_prompt, chunk, paths_map)
        if not problems:
            print(f"    ✓ смысл в порядке")
            break
        print(f"    ✗ проблем: {len(problems)}")
        for p in problems[:5]:
            print(f"      · {p['file']}: {p['reason']} → {p['suggest'] or '?'}")
        fixes = _ask_sorter_fix(client, model, sorter_prompt, chunk, problems)
        if not fixes:
            break
        paths_map.update(fixes)
        print(f"    исправлено: {len(fixes)}")
    return paths_map


# ════════════════════════════════════════════════════════════════
#  Агент 3
# ════════════════════════════════════════════════════════════════
def _ask_tree_structure(client, model, prompt, folder_stats, top_categories):
    payload = {"folders": folder_stats, "top_categories": top_categories}
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    print(f"    [tree stage 1] {len(folder_stats)}", end="", flush=True)
    try:
        t0 = time.time()
        chunks = []
        for part in client.chat(
            model=model, messages=messages, format=JSON_OBJECT_SCHEMA,
            options={"temperature": 0.1, "num_predict": NUM_PREDICT_STRUCT,
                     "num_ctx": NUM_CTX},
            keep_alive="10m", stream=True,
        ):
            chunks.append(part["message"]["content"])
            print(".", end="", flush=True)
        content = "".join(chunks)
        _timed_print(t0)
    except KeyboardInterrupt:
        raise
    except Exception:
        return {"ok": True, "issues": []}
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return {"ok": True, "issues": []}
    if not isinstance(parsed, dict):
        return {"ok": True, "issues": []}
    raw = parsed.get("issues", [])
    if not isinstance(raw, list):
        raw = []
    allowed = {"merge", "rename_folder", "too_specific"}
    clean = [i for i in raw if isinstance(i, dict) and i.get("type") in allowed]
    for iss in clean:
        if iss.get("type") == "too_specific" and not iss.get("files"):
            iss["files"] = []
        if iss.get("to"):
            iss["to"] = _sanitize_suggest(iss["to"])
        if iss.get("suggest"):
            iss["suggest"] = _sanitize_suggest(iss["suggest"])
    return {"ok": parsed.get("ok", not clean), "issues": clean}


def _ask_tree_files(client, model, prompt, batch_paths, tegs):
    payload = {
        "files": {fname: {"path": path, "tags": tegs.get(fname, [])}
                  for fname, path in batch_paths.items()}
    }
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    print(f"      batch ({len(batch_paths)})", end="", flush=True)
    try:
        t0 = time.time()
        chunks = []
        for part in client.chat(
            model=model, messages=messages, format=JSON_OBJECT_SCHEMA,
            options={"temperature": 0.1, "num_predict": NUM_PREDICT_FILES,
                     "num_ctx": NUM_CTX, "repeat_penalty": 1.15},
            keep_alive="10m", stream=True,
        ):
            chunks.append(part["message"]["content"])
            print(".", end="", flush=True)
        content = "".join(chunks)
        _timed_print(t0)
    except KeyboardInterrupt:
        raise
    except Exception:
        return []
    content = content.strip()
    if not content.startswith("{"):
        return []
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, dict):
        return []
    raw = parsed.get("issues", [])
    if not isinstance(raw, list):
        return []
    allowed = {"misplaced_file", "inconsistent"}
    clean = []
    for iss in raw:
        if not isinstance(iss, dict) or iss.get("type") not in allowed:
            continue
        if iss["type"] == "misplaced_file" and iss.get("file") not in batch_paths:
            continue
        if iss.get("suggest"):
            iss["suggest"] = _sanitize_suggest(iss["suggest"])
        clean.append(iss)
    return clean


# ════════════════════════════════════════════════════════════════
#  Применение правок
# ════════════════════════════════════════════════════════════════
def _resolve_folder(spec: str, existing_folders: set, hint_src: str = "",
                    is_code: bool = False) -> str:
    spec = (spec or "").strip("/")
    if not spec:
        return ""

    first = spec.split("/")[0]
    if first in WHITELIST_ROOTS:
        return _sanitize_suggest(spec)
    if first.lower() in BAD_ROOTS:
        return _sanitize_suggest(spec)

    if existing_folders:
        spec_low = spec.lower()
        cands = []
        for f in existing_folders:
            fl = f.lower()
            if fl == spec_low or fl.endswith("/" + spec_low):
                cands.append(f)
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1 and hint_src:
            src_root = hint_src.strip("/").split("/")[0]
            if src_root in WHITELIST_ROOTS:
                filt = [f for f in cands if f.startswith(src_root + "/")]
                if len(filt) == 1:
                    return filt[0]

    if is_code:
        if not spec.lower().startswith("programming"):
            return _sanitize_suggest(f"Technology/Programming/{spec}")
        return _sanitize_suggest(f"Technology/{spec}")

    if hint_src:
        src_root = hint_src.strip("/").split("/")[0]
        if src_root in WHITELIST_ROOTS:
            return _sanitize_suggest(f"{src_root}/{spec}")

    return _sanitize_suggest(spec)


def _apply_tree_fixes(all_paths_map, issues, tegs, allow_cross_top=False,
                      skip_refine_programming=False, extra_folders=None):
    """
    Возвращает (fixed_map, applied, skipped, folders_to_delete).
    При delete_folder с файлами внутри папки выполняется авто-эвакуация
    файлов в соседнюю папку по тегам (или <parent>/General).
    """
    fixed = dict(all_paths_map)
    applied, skipped = [], []
    folders_to_delete: list[str] = []
    extra_folders = set(extra_folders or [])

    def _valid_folder(folder):
        if not folder or " " in folder:
            return False
        parts = [p for p in folder.split("/") if p]
        if not (0 < len(parts) < MAX_PARTS):
            return False
        if parts[0] not in WHITELIST_ROOTS:
            return False
        return all(re.fullmatch(r"[A-Za-z0-9_]+", p) for p in parts)

    def _same_top(a, b):
        return bool(a and b and a.split("/")[0] == b.split("/")[0])

    def _rename_prefix(src, dst):
        src_p, dst_p = src + "/", dst + "/"
        n = 0
        for fname, path in fixed.items():
            if path.startswith(src_p):
                fixed[fname] = dst_p + path[len(src_p):]
                n += 1
        return n

    def _collect_folders():
        s = set(extra_folders)
        for path in fixed.values():
            parts = path.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                s.add("/".join(parts[:i]))
        return s

    for iss in issues:
        t = iss.get("type")
        existing = _collect_folders()

        if t in ("merge", "rename_folder"):
            raw_src = (iss.get("from") or "").strip("/")
            raw_dst = (iss.get("to") or "").strip("/")
            src = _resolve_folder(raw_src, existing, "")
            dst = _resolve_folder(raw_dst, existing, hint_src=src)
            if (not src or not _valid_folder(src) or not dst
                    or not _valid_folder(dst) or src == dst):
                skipped.append({"issue": iss,
                                "why": f"bad from/to ({raw_src!r}→{src!r} "
                                       f"→ {raw_dst!r}→{dst!r})"})
                continue
            if not allow_cross_top and not _same_top(src, dst):
                skipped.append({"issue": iss,
                                "why": f"cross top-level ({src} → {dst})"})
                continue
            if dst.startswith(src + "/"):
                skipped.append({"issue": iss, "why": "dst inside src"})
                continue
            n = _rename_prefix(src, dst)
            if n:
                applied.append(f"{t} {src}/ → {dst}/ ({n})")
            else:
                skipped.append({"issue": iss, "why": "нет файлов"})

        elif t == "too_specific":
            raw_suggest = iss.get("suggest") or ""
            files = iss.get("files") or []
            hint = ""
            if files and files[0] in fixed:
                hint = "/".join(fixed[files[0]].split("/")[:-1])
            target = _resolve_folder(raw_suggest, existing, hint_src=hint)
            if not target or not _valid_folder(target):
                skipped.append({"issue": iss,
                                "why": f"bad target ({raw_suggest!r}→{target!r})"})
                continue
            for fname in files:
                if fname not in fixed:
                    continue
                if not _dest_matches_top(fname, target):
                    skipped.append({"issue": iss,
                                    "why": f"bad top {fname} → {target}"})
                    continue
                current = fixed[fname]
                is_promotion = current.startswith(target + "/")
                if not is_promotion and not _path_matches_tags(fname, target, tegs):
                    skipped.append({"issue": iss,
                                    "why": f"no tag match {fname}"})
                    continue
                new_path = f"{target}/{fname}"
                if len(new_path.split("/")) > MAX_PARTS:
                    skipped.append({"issue": iss, "why": "too deep"})
                    continue
                applied.append(f"move {current} → {new_path}")
                fixed[fname] = new_path

        elif t == "misplaced_file":
            fname = iss.get("file")
            raw_suggest = iss.get("suggest") or ""
            if fname not in fixed:
                skipped.append({"issue": iss, "why": f"unknown file {fname}"})
                continue
            hint = "/".join(fixed[fname].split("/")[:-1])
            is_code = _is_code_file(fname)
            target = _resolve_folder(raw_suggest, existing,
                                     hint_src=hint, is_code=is_code)
            if not target or not _valid_folder(target):
                skipped.append({"issue": iss,
                                "why": f"bad target ({raw_suggest!r}→{target!r})"})
                continue
            if not _dest_matches_top(fname, target):
                skipped.append({"issue": iss,
                                "why": f"bad top {fname} → {target}"})
                continue
            if not is_code and not _path_matches_tags(fname, target, tegs):
                skipped.append({"issue": iss, "why": "no tag match"})
                continue
            new_path = f"{target}/{fname}"
            if len(new_path.split("/")) > MAX_PARTS:
                skipped.append({"issue": iss, "why": "too deep"})
                continue
            if new_path != fixed[fname]:
                applied.append(f"move {fixed[fname]} → {new_path}")
                fixed[fname] = new_path

        elif t == "inconsistent":
            raw_suggest = iss.get("suggest") or ""
            raw_folders = iss.get("folders") or []
            hint = raw_folders[0] if raw_folders else ""
            target = _resolve_folder(raw_suggest, existing, hint_src=hint)
            if not target or not raw_folders or not _valid_folder(target):
                skipped.append({"issue": iss, "why": "bad target"})
                continue
            resolved_folders = []
            for rf in raw_folders:
                rf_res = _resolve_folder(rf, existing, hint_src=target)
                if rf_res and _valid_folder(rf_res):
                    resolved_folders.append(rf_res)
            if not resolved_folders:
                skipped.append({"issue": iss, "why": "bad folders"})
                continue
            if not allow_cross_top:
                target_top = target.split("/")[0]
                if not all(f.split("/")[0] == target_top
                           for f in resolved_folders):
                    skipped.append({"issue": iss, "why": "cross top-level"})
                    continue
            affected = [f for f, p in fixed.items()
                        if any(p.startswith(fd + "/")
                               for fd in resolved_folders)]
            if not all(_path_matches_tags(f, target, tegs) for f in affected):
                skipped.append({"issue": iss, "why": "no tag match"})
                continue
            for src in resolved_folders:
                if src != target and _rename_prefix(src, target):
                    applied.append(f"inconsistent {src}/ → {target}/")

        elif t == "move_files":
            raw_target = iss.get("suggest") or iss.get("to") or ""
            files = iss.get("files") or []
            if not files:
                skipped.append({"issue": iss, "why": "no files"})
                continue
            hint = ""
            for fn in files:
                if fn in fixed:
                    hint = "/".join(fixed[fn].split("/")[:-1])
                    break
            is_code = any(_is_code_file(fn) for fn in files)
            target = _resolve_folder(raw_target, existing,
                                     hint_src=hint, is_code=is_code)
            if not target or not _valid_folder(target):
                skipped.append({"issue": iss,
                                "why": f"bad target ({raw_target!r}→{target!r})"})
                continue
            for fname in files:
                if fname not in fixed:
                    skipped.append({"issue": iss,
                                    "why": f"unknown file {fname}"})
                    continue
                if not _dest_matches_top(fname, target):
                    skipped.append({"issue": iss,
                                    "why": f"bad top {fname} → {target}"})
                    continue
                new_path = f"{target}/{fname}"
                if len(new_path.split("/")) > MAX_PARTS:
                    skipped.append({"issue": iss, "why": "too deep"})
                    continue
                if new_path != fixed[fname]:
                    applied.append(f"move {fixed[fname]} → {new_path}")
                    fixed[fname] = new_path

        elif t in ("delete_folder", "remove_folder"):
            raw_folder = (iss.get("folder") or iss.get("from") or "").strip("/")
            folder = _resolve_folder(raw_folder, existing)
            if not folder or not _valid_folder(folder):
                skipped.append({"issue": iss,
                                "why": f"bad folder ({raw_folder!r}→{folder!r})"})
                continue
            if folder.count("/") < 1:
                skipped.append({"issue": iss,
                                "why": f"нельзя удалить корень {folder!r}"})
                continue

            under = [fn for fn, p in fixed.items()
                     if p.startswith(folder + "/")]

            if under:
                # АВТО-ЭВАКУАЦИЯ: выселяем файлы из папки перед удалением
                parent = folder.rsplit("/", 1)[0]
                siblings = [f for f in existing
                            if f.startswith(parent + "/")
                            and f != folder
                            and f.count("/") == folder.count("/")]
                evacuated = 0
                for fn in list(under):
                    cur_p = fixed[fn]
                    matched_sibs = [s for s in siblings
                                    if _path_matches_tags(fn, s, tegs)]
                    if matched_sibs:
                        target = sorted(matched_sibs,
                                        key=lambda x: len(x))[0]
                    else:
                        target = f"{parent}/General"
                        if len(target.split("/")) >= MAX_PARTS:
                            target = parent
                    # проверка верхнего уровня для кода/не-кода
                    if not _dest_matches_top(fn, target):
                        target = parent if _dest_matches_top(fn, parent) \
                            else "Other"
                    new_p = f"{target}/{fn}"
                    if len(new_p.split("/")) > MAX_PARTS:
                        new_p = f"{parent}/{fn}"
                    if len(new_p.split("/")) > MAX_PARTS:
                        continue
                    fixed[fn] = new_p
                    applied.append(
                        f"evacuate {cur_p} → {new_p} "
                        f"(перед удалением {folder}/)")
                    evacuated += 1

                under_after = [fn for fn, p in fixed.items()
                               if p.startswith(folder + "/")]
                if under_after:
                    skipped.append({
                        "issue": iss,
                        "why": f"не удалось эвакуировать "
                               f"{len(under_after)} файл(ов) из {folder}/"
                    })
                    continue

            if folder in folders_to_delete:
                skipped.append({"issue": iss,
                                "why": "уже в списке на удаление"})
                continue
            folders_to_delete.append(folder)
            applied.append(f"delete_folder {folder}/")

    ok, err = validate_paths(list(fixed.values()), set(tegs.keys()), tegs)
    if not ok:
        print(f"    [tree-fix] сломали формат ({err}) — откат")
        return dict(all_paths_map), [], [{"why": f"rollback: {err}"}], []

    if (applied and not skip_refine_programming
            and not folders_to_delete):
        refined = _refine_programming_paths(fixed, silent=True)
        if refined:
            applied.append(f"refine: {refined}")
            ok2, err2 = validate_paths(list(fixed.values()),
                                       set(tegs.keys()), tegs)
            if not ok2:
                return dict(all_paths_map), [], [{"why": f"rollback: {err2}"}], []

    return fixed, applied, skipped, folders_to_delete


def _tree_validation_staged(client, model, structure_prompt, files_prompt,
                             all_paths_map, tegs):
    total_issues = 0
    folder_stats = _build_folder_stats(all_paths_map, tegs)
    top_cats = sorted({p.split("/")[0] for p in all_paths_map.values()})

    print(f"\n  [этап 1/2] структура")
    struct = _ask_tree_structure(client, model, structure_prompt,
                                  folder_stats, top_cats)
    struct_issues = struct.get("issues", [])
    if struct_issues:
        print(f"    ✗ проблем: {len(struct_issues)}")
        for iss in struct_issues[:10]:
            print(f"      · {iss.get('type')}: {iss.get('reason', '')}")
        for iss in struct_issues:
            if iss.get("type") == "too_specific" and not iss.get("files"):
                folder = (iss.get("folder") or "").strip("/") + "/"
                iss["files"] = [f for f, p in all_paths_map.items()
                                if p.startswith(folder)]
        fixed_map, applied, _, _ = _apply_tree_fixes(all_paths_map,
                                                     struct_issues, tegs)
        if applied:
            print(f"    ✓ применено: {len(applied)}")
            for line in applied[:10]:
                print(f"      {line}")
            all_paths_map = fixed_map
        total_issues += len(struct_issues)
    else:
        print(f"    ✓ структура в порядке")

    print(f"\n  [этап 2/2] смысл файлов")
    items = list(all_paths_map.items())
    batches = [items[i:i + TREE_FILE_BATCH]
               for i in range(0, len(items), TREE_FILE_BATCH)]
    print(f"    батчей: {len(batches)}")
    all_file_issues = []
    for idx, batch in enumerate(batches, 1):
        print(f"    [{idx}/{len(batches)}]", end="")
        try:
            all_file_issues.extend(
                _ask_tree_files(client, model, files_prompt, dict(batch), tegs))
        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"      [skip] {e}")

    if all_file_issues:
        print(f"    ✗ проблем: {len(all_file_issues)}")
        for iss in all_file_issues[:10]:
            print(f"      · {iss.get('type')}: {iss.get('reason', '')}")
        fixed_map, applied, _, _ = _apply_tree_fixes(all_paths_map,
                                                     all_file_issues, tegs)
        if applied:
            print(f"    ✓ применено: {len(applied)}")
            for line in applied[:10]:
                print(f"      {line}")
            all_paths_map = fixed_map
        total_issues += len(all_file_issues)
    else:
        print(f"    ✓ смысл в порядке")
    return all_paths_map, total_issues


# ════════════════════════════════════════════════════════════════
#  Retry
# ════════════════════════════════════════════════════════════════
def _needs_retry(fname, path, tegs):
    if not tegs.get(fname):
        return False
    top = path.split("/")[0]
    if top in ("Other", "Unsorted") or top not in WHITELIST_ROOTS:
        return True
    if _is_code_file(fname):
        return not path.startswith("Technology/Programming/")
    return not _path_matches_tags(fname, "/".join(path.split("/")[:-1]), tegs)


def _retry_unresolved(client, model, base_prompt, all_paths_map, tegs):
    candidates = {f: tegs[f] for f, p in all_paths_map.items()
                  if _needs_retry(f, p, tegs)}
    if not candidates:
        return 0

    hint_prompt = base_prompt + (
        "\n\n━━━ ВАЖНО ━━━\n"
        "У всех файлов ниже ЕСТЬ теги. НЕ ИСПОЛЬЗУЙ Other и НЕ ИСПОЛЬЗУЙ Unsorted.\n"
        "Выбери подходящую категорию из whitelist. Для кода — Technology/Programming/<тема>/file.\n"
        "Категория должна ОТРАЖАТЬ теги: если в тегах 'landscape' — должно быть Landscape в пути."
    )

    items = list(candidates.items())
    batches = [items[i:i + BATCH_SIZE] for i in range(0, len(items), BATCH_SIZE)]
    print(f"[retry unresolved] файлов: {len(candidates)}, батчей: {len(batches)}")

    fixed = 0
    for idx, batch in enumerate(batches, 1):
        chunk = dict(batch)
        expected = set(chunk.keys())
        print(f"  [{idx}/{len(batches)}]", end="")
        try:
            paths = _ask_sorter(client, model, hint_prompt, chunk)
        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"  [skip] {e}")
            continue
        for p in paths:
            fname = p.split("/")[-1]
            if fname not in expected:
                continue
            top = p.split("/")[0]
            if top not in ("Other", "Unsorted") and top in WHITELIST_ROOTS:
                all_paths_map[fname] = p
                fixed += 1
    print(f"\n[retry unresolved] исправлено: {fixed}/{len(candidates)}")
    return fixed


# ════════════════════════════════════════════════════════════════
#  Оркестратор первичной сортировки
# ════════════════════════════════════════════════════════════════
def Teg_analyse(directory: str,
                user_preferences: str = "",
                folder_context: str = "") -> list[str]:
    base = PROMPTS_DIR

    if not folder_context and directory:
        folder_context = os.path.basename(
            os.path.normpath(os.path.abspath(directory)))

    sorter_prompt    = (base / "teg_analyse_prompt.txt").read_text(encoding="utf-8")
    validator_prompt = (base / "validate_paths_prompt.txt").read_text(encoding="utf-8")
    structure_prompt = (base / "validate_tree_structure_prompt.txt").read_text(encoding="utf-8")
    files_prompt     = (base / "validate_tree_files_prompt.txt").read_text(encoding="utf-8")

    overlay = _build_prompt_overlay(user_preferences, folder_context)
    if overlay:
        sorter_prompt += overlay
        validator_prompt += overlay
        structure_prompt += overlay
        files_prompt += overlay
        if folder_context:
            print(f"[prefs] folder_context={folder_context!r}", flush=True)
        if user_preferences and user_preferences.strip():
            print(f"[prefs] user_preferences={user_preferences.strip()[:120]!r}",
                  flush=True)

    with open(base / "tegs.json", "r", encoding="utf-8") as f:
        tegs = json.load(f)

    if directory and os.path.isdir(directory):
        existing = set(os.listdir(directory))
        missing = [f for f in tegs if f not in existing]
        if missing:
            print(f"[warn] {len(missing)} file(s) from tegs.json not found in "
                  f"{directory}: {missing[:5]}{'…' if len(missing) > 5 else ''}")
            tegs = {f: t for f, t in tegs.items() if f in existing}

    if not tegs:
        _safe_dump(base / "new_paths.json", [])
        print("[]")
        return []

    client = Client(timeout=CLIENT_TIMEOUT)
    items = list(tegs.items())
    batches = [items[i:i + BATCH_SIZE] for i in range(0, len(items), BATCH_SIZE)]
    print(f"Всего файлов: {len(items)}, батчей: {len(batches)}")
    print(f"Prompts dir : {base}")
    print(f"Target dir  : {directory}")
    print(f"Folder ctx  : {folder_context!r}")

    all_paths_map = {}
    start_total = time.time()

    try:
        for idx, batch in enumerate(batches, 1):
            chunk = dict(batch)
            print(f"\n═══ Батч {idx}/{len(batches)} — {len(chunk)} ═══")
            result = _sort_with_validation(
                client, "qwen2.5:7b", sorter_prompt, validator_prompt, chunk)
            all_paths_map.update(result)
            _safe_dump(base / "new_paths.json",
                       [all_paths_map[f] for f in tegs if f in all_paths_map])
    except KeyboardInterrupt:
        print("\n[!] Прервано.")
        _safe_dump(base / "new_paths.json",
                   [all_paths_map[f] for f in tegs if f in all_paths_map])
        return list(all_paths_map.values())

    for f in tegs:
        if f not in all_paths_map:
            all_paths_map[f] = f"Other/{f}"

    print("\n[retry unresolved]")
    _retry_unresolved(client, "qwen2.5:7b", sorter_prompt, all_paths_map, tegs)
    _safe_dump(base / "new_paths.json", [all_paths_map[f] for f in tegs])

    print("\n[refine programming paths]")
    t = time.time()
    n = _refine_programming_paths(all_paths_map)
    _timed_print(t, f", {n}")
    _safe_dump(base / "new_paths.json", [all_paths_map[f] for f in tegs])

    print("\n═══ Tree validation ═══")
    for round_no in range(1, MAX_TREE_ROUNDS + 1):
        print(f"\n[tree round {round_no}/{MAX_TREE_ROUNDS}]")
        t = time.time()
        all_paths_map, issues_count = _tree_validation_staged(
            client, "qwen2.5:7b", structure_prompt, files_prompt,
            all_paths_map, tegs)
        _safe_dump(base / "new_paths.json", [all_paths_map[f] for f in tegs])
        _timed_print(t, " round")
        if issues_count == 0:
            print(f"  ✓ логично")
            break
        print(f"  → issues: {issues_count}")

    print("\n[final retry unresolved]")
    _retry_unresolved(client, "qwen2.5:7b", sorter_prompt, all_paths_map, tegs)

    print("\n[final refine]")
    _refine_programming_paths(all_paths_map)
    _safe_dump(base / "new_paths.json", [all_paths_map[f] for f in tegs])

    if folder_context:
        for _fn, _p in list(all_paths_map.items()):
            _parts = _p.split("/")
            if (len(_parts) >= 2
                    and _parts[0].lower() == folder_context.lower()
                    and _parts[1] in WHITELIST_ROOTS):
                all_paths_map[_fn] = "/".join(_parts[1:])

    final = [all_paths_map[f] for f in tegs]
    ok, err = validate_paths(final, set(tegs.keys()), tegs)
    if not ok:
        print(f"[!] Финальная валидация: {err}")
    _safe_dump(base / "new_paths.json", final)

    others = sum(1 for p in final if p.split("/")[0] == "Other")
    unsorted = sum(1 for p in final if p.split("/")[0] == "Unsorted")
    print(f"\nГотово: {len(final)}, Other/: {others}, Unsorted/: {unsorted}")
    print(f"Время: {time.time() - start_total:.0f}с")
    print(json.dumps(final, ensure_ascii=False, indent=2))
    return final


# ════════════════════════════════════════════════════════════════
#  ДОРАБОТКА: redistribute_folder
# ════════════════════════════════════════════════════════════════
def _build_redistribute_prompt(folder: str, fallback: str) -> str:
    folder_short = folder.split("/")[-1]
    return (
        f"Ты — раскладчик файлов. На вход получаешь словарь "
        f"{{filename: [tags, ...]}} для файлов, которые лежат ПРЯМО в "
        f"папке `{folder}/` (не в подпапках). Разложи их по подпапкам "
        f"на основе тегов.\n\n"
        f"━━━ ЖЁСТКОЕ ТРЕБОВАНИЕ ━━━\n"
        f"Каждый возвращаемый путь ОБЯЗАН начинаться с `{folder}/` — "
        f"НЕ ВЫХОДИ за пределы `{folder}/`. Файлы должны остаться "
        f"ВНУТРИ `{folder}`.\n\n"
        f"━━━ ФОРМАТ ОТВЕТА ━━━\n"
        f"JSON-массив строк. Каждый элемент — полный путь вида "
        f"`{folder}/<Subfolder>/<filename>` "
        f"(или `{folder}/<Sub1>/<Sub2>/<filename>`).\n"
        f"Длина = числу входных файлов. Имя файла — точно как во входе.\n\n"
        f"━━━ ПРАВИЛА ━━━\n"
        f"- Подпапки называй по смыслу тегов, PascalCase, без пробелов: "
        f"Sorting, Graphs, Trees, Math, Testing, DataStructures, "
        f"MachineLearning, Web, etc.\n"
        f"- НЕ создавай подпапку `{folder_short}` внутри `{folder}/` — "
        f"это дублирование имени.\n"
        f"- Если для файла не подходит ни одна тематическая подпапка "
        f"(только тег `c` или `code` без специфики) — клади в "
        f"`{folder}/{fallback}/<filename>`.\n"
        f"- НЕ оставляй файл в корне `{folder}/` — файлы должны попасть "
        f"в подпапку.\n"
        f"- Максимум 5 уровней папок.\n"
        f"- Не повторяй теги в имени папки.\n"
        f"- Учитывай только теги, не имя файла.\n\n"
        f"Верни только JSON-массив строк. Никакого текста до или после."
    )


def _redistribute_ops(issues, all_paths_map, tegs, client, base_sorter_prompt=""):
    ops, applied, skipped = [], [], []

    existing_folders = set()
    for path in all_paths_map.values():
        parts = path.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            existing_folders.add("/".join(parts[:i]))

    for iss in issues:
        raw_folder = (iss.get("folder") or iss.get("from") or "").strip("/")
        folder = _resolve_folder(raw_folder, existing_folders)
        if not folder:
            skipped.append({"issue": iss,
                            "why": f"bad folder {raw_folder!r}"})
            continue

        recursive = bool(iss.get("recursive", False))
        fallback_name = (iss.get("fallback") or "General").strip().strip("/")
        fallback_name = re.sub(r"[^A-Za-z0-9_]", "", fallback_name) or "General"
        prefix = folder + "/"

        if recursive:
            affected = {fn: p for fn, p in all_paths_map.items()
                        if p.startswith(prefix)}
        else:
            affected = {fn: p for fn, p in all_paths_map.items()
                        if p.startswith(prefix)
                        and "/" not in p[len(prefix):]}

        if not affected:
            skipped.append({
                "issue": iss,
                "why": f"нет файлов в {folder}/"
                       f"{' (recursive)' if recursive else ' (только корень)'}",
            })
            continue

        chunk = {fn: tegs.get(fn, []) for fn in affected}
        redistrib_prompt = _build_redistribute_prompt(folder, fallback_name)

        print(f"    [redistribute] {folder}/"
              f"{'**' if recursive else '*'}: {len(chunk)} → sort "
              f"(inside {folder})", flush=True)

        try:
            sorted_paths = _ask_sorter(client, "qwen2.5:7b",
                                        redistrib_prompt, chunk)
        except Exception as e:
            skipped.append({"issue": iss, "why": f"sort error: {e}"})
            continue

        by_target: dict[str, list[str]] = {}
        fallback_files: list[str] = []
        outside_files: list[str] = []

        for new_p in sorted_paths:
            fname = new_p.split("/")[-1]
            if fname not in affected:
                continue
            old_p = affected[fname]
            target_folder = "/".join(new_p.split("/")[:-1])
            old_parent = "/".join(old_p.split("/")[:-1])
            is_direct = old_parent == folder

            if not new_p.startswith(prefix):
                outside_files.append(f"{fname} → {new_p}")
                if is_direct:
                    fallback_files.append(fname)
                continue

            if target_folder == folder:
                fallback_files.append(fname)
                continue

            if new_p == old_p:
                continue
            by_target.setdefault(target_folder, []).append(fname)

        if outside_files:
            print(f"    [redistribute] sorter предложил вне {folder}/: "
                  f"{outside_files[:5]}"
                  f"{'…' if len(outside_files) > 5 else ''}", flush=True)

        for target, flist in by_target.items():
            ops.append({"type": "move_files", "files": flist, "to": target,
                        "reason": f"redistribute {folder}"})

        if fallback_files:
            fb_target = f"{folder}/{fallback_name}"
            ops.append({"type": "move_files", "files": fallback_files,
                        "to": fb_target,
                        "reason": f"redistribute fallback {folder}→{fb_target}"})

        applied.append(
            f"redistribute {folder}/ ({len(affected)} файлов: "
            f"{len(by_target)} подпапок, {len(fallback_files)} в "
            f"'{fallback_name}', {len(outside_files)} ушли за пределы → fallback)"
        )

    return ops, applied, skipped


# ════════════════════════════════════════════════════════════════
#  ДОРАБОТКА ДЕРЕВА ПО ПРОМПТУ ПОЛЬЗОВАТЕЛЯ
# ════════════════════════════════════════════════════════════════
def refine_tree_by_prompt(directory: str,
                          instruction: str,
                          current_paths: list[str] | None = None,
                          folder_context: str = "") -> dict:
    base = PROMPTS_DIR

    if current_paths is None:
        np = base / "new_paths.json"
        if not np.exists():
            return {"ok": False, "error": "new_paths.json not found",
                    "before": [], "after": [], "changes": [],
                    "applied": [], "skipped": [], "folders_to_delete": []}
        try:
            current_paths = json.loads(np.read_text(encoding="utf-8"))
        except Exception as e:
            return {"ok": False, "error": f"bad new_paths.json: {e}",
                    "before": [], "after": [], "changes": [],
                    "applied": [], "skipped": [], "folders_to_delete": []}

    if not isinstance(current_paths, list) or not current_paths:
        return {"ok": False, "error": "empty current_paths",
                "before": [], "after": [], "changes": [],
                "applied": [], "skipped": [], "folders_to_delete": []}

    if not folder_context and directory:
        folder_context = os.path.basename(
            os.path.normpath(os.path.abspath(directory)))

    before_map = {}
    for p in current_paths:
        if not isinstance(p, str) or "/" not in p:
            continue
        fname = p.split("/")[-1]
        before_map[fname] = p

    if not before_map:
        return {"ok": False, "error": "no valid paths in current_paths",
                "before": [], "after": [], "changes": [],
                "applied": [], "skipped": [], "folders_to_delete": []}

    tegs_path = base / "tegs.json"
    tegs_all: dict = {}
    if tegs_path.exists():
        try:
            tegs_all = json.loads(tegs_path.read_text(encoding="utf-8"))
        except Exception:
            tegs_all = {}
    tegs = {fname: tegs_all.get(fname, []) for fname in before_map}

    # Сканируем диск: папки, которых нет в плане
    disk_folders: set[str] = set()
    if directory and os.path.isdir(directory):
        try:
            for _root, _dirs, _files in os.walk(directory):
                for _d in _dirs:
                    _full = os.path.join(_root, _d)
                    _rel = os.path.relpath(_full, directory).replace("\\", "/")
                    disk_folders.add(_rel)
        except Exception:
            pass

    plan_folders: set[str] = set()
    for _p in before_map.values():
        _parts = _p.split("/")[:-1]
        for i in range(1, len(_parts) + 1):
            plan_folders.add("/".join(_parts[:i]))

    orphan_folders = sorted(disk_folders - plan_folders)

    prompt_file = base / "refine_tree_prompt.txt"
    if prompt_file.exists():
        prompt = prompt_file.read_text(encoding="utf-8")
    else:
        prompt = (
            "Ты — архитектор дерева директорий. Верни JSON-объект "
            '{"ok": bool, "issues": [...]} с операциями '
            "(merge, rename_folder, misplaced_file, inconsistent, move_files, "
            "redistribute_folder, delete_folder).\n"
            "Каждый файл имеет tags — используй их. "
            "Первый сегмент пути — из whitelist. PascalCase, без пробелов, ≤5 уровней. "
            "Имена файлов не меняй. Код (.c/.cpp/.py) — Technology/Programming/...\n"
            "Верни только JSON."
        )

    if folder_context:
        prompt += (
            "\n\n━━━ КОНТЕКСТ ЦЕЛЕВОЙ ПАПКИ ━━━\n"
            f"Файлы лежат в директории {folder_context!r}. "
            f"ЗАПРЕЩЕНО использовать {folder_context!r} как сегмент пути.\n"
        )

    payload = {
        "files": before_map,
        "tags": tegs,
        "instruction": instruction,
    }
    if folder_context:
        payload["folder_context"] = folder_context
    if orphan_folders:
        payload["orphan_folders"] = orphan_folders

    print(f"[refine] instruction: {instruction[:120]!r}", flush=True)
    print(f"[refine] files: {len(before_map)}", flush=True)
    print(f"[refine] tags:  {sum(len(v) for v in tegs.values())} шт. "
          f"({sum(1 for v in tegs.values() if v)} файлов с тегами)", flush=True)
    print(f"[refine] orphan_folders: {len(orphan_folders)}", flush=True)
    for _of in orphan_folders[:10]:
        print(f"  · {_of}", flush=True)
    if len(orphan_folders) > 10:
        print(f"  … и ещё {len(orphan_folders) - 10}", flush=True)
    print(f"[refine] folder_context: {folder_context!r}", flush=True)

    client = Client(timeout=CLIENT_TIMEOUT)
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]

    try:
        print("    [refine-llm]", end="", flush=True)
        t0 = time.time()
        chunks = []
        for part in client.chat(
            model="qwen2.5:7b", messages=messages, format=JSON_OBJECT_SCHEMA,
            options={"temperature": 0.1, "num_predict": 2000, "num_ctx": 8192},
            keep_alive="10m", stream=True,
        ):
            chunks.append(part["message"]["content"])
            print(".", end="", flush=True)
        content = "".join(chunks)
        _timed_print(t0)
    except KeyboardInterrupt:
        raise
    except Exception as e:
        return {"ok": False, "error": f"LLM error: {e}",
                "before": list(before_map.values()),
                "after": list(before_map.values()),
                "changes": [], "applied": [], "skipped": [],
                "folders_to_delete": []}

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as e:
        return {"ok": False,
                "error": f"JSON decode: {e}\n{content[:300]}",
                "before": list(before_map.values()),
                "after": list(before_map.values()),
                "changes": [], "applied": [], "skipped": [],
                "folders_to_delete": []}

    if not isinstance(parsed, dict):
        return {"ok": False,
                "error": f"not object: {type(parsed).__name__}",
                "before": list(before_map.values()),
                "after": list(before_map.values()),
                "changes": [], "applied": [], "skipped": [],
                "folders_to_delete": []}

    issues = parsed.get("issues", []) or []
    if not isinstance(issues, list):
        issues = []

    if not issues:
        note = parsed.get("note", "") or ""
        print(f"[refine] LLM вернул пустой issues. note={note!r}", flush=True)
        return {"ok": True, "before": list(before_map.values()),
                "after": list(before_map.values()),
                "changes": [], "applied": [], "skipped": [],
                "error": None, "note": note, "folders_to_delete": []}

    allowed = {"merge", "rename_folder", "too_specific",
               "misplaced_file", "inconsistent", "move_files",
               "redistribute_folder", "delete_folder", "remove_folder"}
    clean = [i for i in issues
             if isinstance(i, dict) and i.get("type") in allowed]
    rejected = [i for i in issues
                if isinstance(i, dict) and i.get("type") not in allowed]

    print(f"[refine] LLM предложил {len(clean)} операций "
          f"(отброшено {len(rejected)}):", flush=True)
    for iss in clean:
        t = iss.get("type")
        if t == "redistribute_folder":
            print(f"  · redistribute_folder {iss.get('folder')!r}", flush=True)
        elif t in ("merge", "rename_folder"):
            print(f"  · {t} {iss.get('from')!r} → {iss.get('to')!r}",
                  flush=True)
        elif t == "move_files":
            n = len(iss.get("files") or [])
            print(f"  · move_files ({n}) → {iss.get('to')!r}", flush=True)
        elif t == "misplaced_file":
            print(f"  · misplaced_file {iss.get('file')!r} → "
                  f"{iss.get('suggest')!r}", flush=True)
        elif t == "inconsistent":
            print(f"  · inconsistent → {iss.get('suggest')!r}", flush=True)
        elif t == "too_specific":
            print(f"  · too_specific → {iss.get('suggest')!r}", flush=True)
        elif t in ("delete_folder", "remove_folder"):
            print(f"  · delete_folder {iss.get('folder')!r}", flush=True)
        else:
            print(f"  · {t}", flush=True)
    for r in rejected[:10]:
        print(f"  ✗ отброшен тип: {r.get('type')!r}", flush=True)

    redist_issues = [i for i in clean
                     if i.get("type") == "redistribute_folder"]
    other_issues  = [i for i in clean
                     if i.get("type") != "redistribute_folder"]

    extra_ops, redist_applied, redist_skipped = [], [], []
    if redist_issues:
        extra_ops, redist_applied, redist_skipped = _redistribute_ops(
            redist_issues, before_map, tegs, client)
        if redist_applied:
            print(f"[refine] redistribute подготовлено: "
                  f"{len(redist_applied)} блоков", flush=True)
        if redist_skipped:
            print(f"[refine] redistribute пропущено: "
                  f"{len(redist_skipped)}", flush=True)
            for s in redist_skipped:
                print(f"  · {s.get('why')}", flush=True)

    all_ops = extra_ops + other_issues

    tegs_for_validation = {fname: [] for fname in before_map.keys()}
    fixed_map, applied, skipped, folders_to_delete = _apply_tree_fixes(
        before_map, all_ops, tegs_for_validation,
        allow_cross_top=True, skip_refine_programming=True,
        extra_folders=disk_folders)

    if folder_context:
        for _fn, _p in list(fixed_map.items()):
            _parts = _p.split("/")
            if (len(_parts) >= 2
                    and _parts[0].lower() == folder_context.lower()
                    and _parts[1] in WHITELIST_ROOTS):
                fixed_map[_fn] = "/".join(_parts[1:])

    applied_all = redist_applied + applied
    skipped_all = redist_skipped + skipped

    if applied_all:
        print(f"[refine] ПРИМЕНЕНО: {len(applied_all)}", flush=True)
        for a in applied_all:
            print(f"  ✓ {a}", flush=True)
    if skipped_all:
        print(f"[refine] ПРОПУЩЕНО: {len(skipped_all)}", flush=True)
        for s in skipped_all[:20]:
            why = s.get("why") if isinstance(s, dict) else str(s)
            print(f"  · {why}", flush=True)

    changes = []
    for fname, old_path in before_map.items():
        new_path = fixed_map.get(fname, old_path)
        if new_path != old_path:
            changes.append({"file": fname, "from": old_path, "to": new_path})

    note = parsed.get("note", "") or ""
    if all_ops and not applied_all and not folders_to_delete:
        note = (note + " | " if note else "") + (
            f"Ни одна из {len(all_ops)} операций не применилась — см. skipped.")
    elif skipped_all and (applied_all or folders_to_delete):
        note = (note + " | " if note else "") + (
            f"Применено {len(applied_all)}, пропущено {len(skipped_all)}.")

    if changes:
        try:
            np = base / "new_paths.json"
            if np.exists():
                backup = base / "new_paths.before_refine.json"
                backup.write_text(np.read_text(encoding="utf-8"),
                                  encoding="utf-8")
            _safe_dump(np, list(fixed_map.values()))
            print(f"[refine] new_paths.json updated: {len(changes)} changes",
                  flush=True)
        except Exception as e:
            print(f"[refine] warn save: {e}", flush=True)

    if folders_to_delete:
        try:
            ftd_path = base / "folders_to_delete.json"
            existing_ftd = []
            if ftd_path.exists():
                try:
                    data = json.loads(ftd_path.read_text(encoding="utf-8"))
                    if isinstance(data, list):
                        existing_ftd = [x for x in data if isinstance(x, str)]
                except Exception:
                    existing_ftd = []
            combined = sorted(set(existing_ftd + folders_to_delete))
            ftd_path.write_text(
                json.dumps(combined, ensure_ascii=False, indent=2),
                encoding="utf-8")
            print(f"[refine] folders_to_delete.json updated: "
                  f"{len(combined)} шт.", flush=True)
        except Exception as e:
            print(f"[refine] warn save folders_to_delete: {e}", flush=True)

    return {"ok": True,
            "before": list(before_map.values()),
            "after": list(fixed_map.values()),
            "changes": changes,
            "applied": applied_all,
            "skipped": skipped_all,
            "folders_to_delete": folders_to_delete,
            "error": None,
            "note": note}


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: python Teg_analyser.py <target_directory>")
        print(f"       (expects tegs.json + prompt .txt files in: {PROMPTS_DIR})")
        sys.exit(1)
    Teg_analyse(sys.argv[1])