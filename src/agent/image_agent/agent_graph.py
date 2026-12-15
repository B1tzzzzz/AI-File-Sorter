import ollama
import json
import os
import tempfile
from pathlib import Path
from PIL import Image

# ─────────────────────────────────────────────────────────────
#  Agent-owned files (results scratch) live HERE — the module's
#  own directory.  The target folder the user is sorting is never
#  touched by this module except for reading the files it is given.
# ─────────────────────────────────────────────────────────────
IMAGE_AGENT_DIR = Path(__file__).resolve().parent
RESULTS_FILE_NAME = "results.json"

# NOTE: extension filtering is NOT done here.
# The orchestrator (graph.py: AGENT_EXTENSIONS["image_agent"]) decides
# which files reach `image_agent()`.  This module only analyzes what it
# is given.


def prepare_image_for_vlm(file_path: str, max_size: tuple = (1024, 1024)) -> str:
    try:
        with Image.open(file_path) as img:
            img_format = img.format.lower() if img.format else 'jpeg'
            if img_format not in ['jpeg', 'png', 'webp']:
                img_format = 'jpeg'

            img.thumbnail(max_size, Image.Resampling.LANCZOS)
            if img.mode in ('RGBA', 'P') and img_format == 'jpeg':
                img = img.convert('RGB')

            temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=f".{img_format}")
            img.save(temp_file.name, format=img_format.upper() if img_format != 'jpg' else 'JPEG')
            return temp_file.name
    except Exception as e:
        print(f"[Warning] Failed to resize image: {e}")
        return file_path


def analyze_image(file_path: str, filename: str) -> list:
    print(f"[Agent] Analyzing {filename}...")

    prompt = f"""
    Analyze the image. Return the answer STRICTLY in JSON format.
    Filename: {filename}
    Extract 3-5 key tags. ALL TAGS MUST BE IN ENGLISH.
    Example: {{"filename": "{filename}", "tags": ["owl", "nature", "bird"]}}
    """

    temp_image_path = prepare_image_for_vlm(file_path)

    try:
        response = ollama.chat(
            model='qwen2.5vl:7b',
            messages=[{
                'role': 'user',
                'content': prompt,
                'images': [temp_image_path]
            }],
            format='json',
            keep_alive="1h"
        )
        result_dict = json.loads(response['message']['content'])
        clean_tags = [tag.strip().lower() for tag in result_dict.get("tags", [])]
        return clean_tags

    except Exception as e:
        print(f"Error in agent for {filename}: {e}")
        return ["error"]

    finally:
        if temp_image_path != file_path and os.path.exists(temp_image_path):
            os.remove(temp_image_path)


# ─────────────────────────────────────────────────────────────
#  Results persistence (module dir, not CWD, not target folder)
# ─────────────────────────────────────────────────────────────
def load_results() -> dict:
    path = IMAGE_AGENT_DIR / RESULTS_FILE_NAME
    if path.exists():
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_results(data: dict) -> None:
    path = IMAGE_AGENT_DIR / RESULTS_FILE_NAME
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
    except Exception as e:
        print(f"  [warn] failed to save results: {e}")


# ─────────────────────────────────────────────────────────────
#  Public API — the orchestrator calls this
# ─────────────────────────────────────────────────────────────
def image_agent(files: list[str]) -> dict[str, list[str]]:
    """
    Analyze the given image files and return their tags.

    Parameters
    ----------
    files : list[str]
        Paths (absolute or relative) to image files.  Extension
        filtering is the caller's responsibility — the orchestrator
        uses ``graph.AGENT_EXTENSIONS["image_agent"]`` to build this
        list.

    Returns
    -------
    dict[str, list[str]]
        ``{basename: [tag1, tag2, ...]}`` for every file that was
        successfully analyzed.  Unreadable / VLM-error files are
        silently skipped.

    Side effects
    ------------
    Writes ``results.json`` into ``IMAGE_AGENT_DIR`` (the module's own
    directory).  Never touches the target folder.
    """
    if not files:
        return {}

    results = load_results()
    output: dict[str, list[str]] = {}

    for file_path in files:
        filename = os.path.basename(file_path)
        tags = analyze_image(file_path, filename)

        # VLM error or empty result → skip; the orchestrator's node will
        # fill in a ["image"] fallback tag for missing files.
        if not tags or (len(tags) == 1 and tags[0] == "error"):
            continue

        output[filename] = tags
        results[filename] = tags
        save_results(results)          # incremental save, crash-safe

    return output


# ─────────────────────────────────────────────────────────────
#  CLI entry point — scans a folder and analyzes every file whose
#  extension is in the list below.  For the orchestrator use-case
#  the scan is done by graph.py, not here.
# ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        # Fallback: use ./test_images next to this module
        folder = IMAGE_AGENT_DIR / "test_images"
        folder.mkdir(exist_ok=True)
        print(f"No folder given, using {folder}")
    else:
        folder = sys.argv[1]
        if not os.path.isdir(folder):
            print(f"ERROR: not a directory: {folder}")
            sys.exit(1)

    exts = ('.jpg', '.jpeg', '.png', '.webp', '.bmp',
            '.raw', '.tiff', '.gif')       # standalone CLI list
    files = [
        os.path.join(folder, f)
        for f in os.listdir(folder)
        if f.lower().endswith(exts)
    ]

    if not files:
        print(f"No images found in {folder}")
        sys.exit(0)

    print(f"Found {len(files)} image(s) in {folder}")
    print(f"Results will be saved to: {IMAGE_AGENT_DIR / RESULTS_FILE_NAME}\n")

    result = image_agent(files)
    print(f"\nAnalyzed: {len(result)}/{len(files)}")
    print(json.dumps(result, indent=4, ensure_ascii=False))