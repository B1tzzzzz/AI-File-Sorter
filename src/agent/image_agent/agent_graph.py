import ollama
import json
import os
import tempfile
from pathlib import Path
from PIL import Image

IMAGE_AGENT_DIR = Path(__file__).resolve().parent
RESULTS_FILE_NAME = "results.json"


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
    Analyze the image and return the answer STRICTLY in JSON format.

    Filename: {filename}

    Extract 5-8 key tags that describe the image as concretely as possible.
    Prioritize SPECIFIC terms over generic ones:
      - subject(s): exact species ("snowy owl", "white tiger"), object ("classic car", "hamburger"),
        person/character if obvious
      - setting / environment ("forest", "urban setting", "night sky", "mountain lake")
      - colors and materials ("yellow", "concrete", "armor")
      - action / pose ("perched", "flying", "mixing")
      - style / domain ("wildlife", "landscape", "geology", "cartoon")

    Good examples:
      ["snowy owl", "perched", "forest", "winter", "wildlife"]
      ["classic car", "yellow", "front view", "urban setting", "vehicle"]
      ["hamburger", "fast food", "cheeseburger", "bun", "close-up"]
      ["night sky", "moon", "lake", "reflection", "landscape"]

    Bad examples (avoid vague tags):
      ["image"], ["photo"], ["picture"], ["animal"], ["object"]

    ALL TAGS MUST BE IN ENGLISH, lowercase, 1-4 words each.
    If the image is ambiguous, still output at least 3 concrete tags from the strongest signals.

    Example output: {{"filename": "{filename}", "tags": ["owl", "bird", "forest", "perched", "wildlife"]}}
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


def image_agent(files: list[str]) -> dict[str, list[str]]:
    if not files:
        return {}

    results = load_results()
    output: dict[str, list[str]] = {}

    for file_path in files:
        filename = os.path.basename(file_path)
        tags = analyze_image(file_path, filename)

        if not tags or (len(tags) == 1 and tags[0] == "error"):
            continue

        output[filename] = tags
        results[filename] = tags
        save_results(results)

    return output


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        folder = IMAGE_AGENT_DIR / "test_images"
        folder.mkdir(exist_ok=True)
        print(f"No folder given, using {folder}")
    else:
        folder = sys.argv[1]
        if not os.path.isdir(folder):
            print(f"ERROR: not a directory: {folder}")
            sys.exit(1)

    exts = ('.jpg', '.jpeg', '.png', '.webp', '.bmp',
            '.raw', '.tiff', '.gif')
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