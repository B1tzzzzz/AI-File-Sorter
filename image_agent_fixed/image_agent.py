import ollama
import json
import os
import tempfile
from PIL import Image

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

def process_folder(folder_path: str) -> str:
    final_result = {}
    valid_extensions = ('.jpg', '.jpeg', '.png', '.webp', '.bmp')
    
    files = os.listdir(folder_path)
    
    for filename in files:
        if filename.lower().endswith(valid_extensions):
            full_path = os.path.join(folder_path, filename)
            tags = analyze_image(full_path, filename)
            final_result[filename] = tags
            
    json_output = json.dumps(final_result, indent=4, ensure_ascii=False)
    
    base_dir = os.path.dirname(os.path.abspath(__file__))
    output_file = os.path.join(base_dir, "results.json")
    
    if os.path.exists(output_file):
        try:
            os.remove(output_file)
        except PermissionError:
            print(f"[Warning] Could not delete {output_file}.")
            
    with open(output_file, "w", encoding="utf-8") as f:
        f.write(json_output)
        
    return json_output

if __name__ == "__main__":
    base_dir = os.path.dirname(os.path.abspath(__file__))
    test_folder = os.path.join(base_dir, "test_images")
    
    if not os.path.exists(test_folder):
        os.makedirs(test_folder)
        print(f"Created folder {test_folder}. Put images there!")
    
    print("Starting folder processing...")
    final_json = process_folder(test_folder)
    
    print("\n--- FINAL JSON FOR ORCHESTRATOR ---")
    print(final_json)
    print(f"\n[Success] Result saved to {os.path.join(base_dir, 'results.json')}!")