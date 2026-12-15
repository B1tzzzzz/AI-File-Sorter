import ollama
import json
import os
from typing import TypedDict, List
from langgraph.graph import StateGraph, START, END


class AgentState(TypedDict):
    file_path: str
    filename: str
    tags: List[str]


def analyze_text_node(state: AgentState):
    print(f"[Node: Analyze] Analyzing {state['filename']}...")

    try:
        with open(state['file_path'], 'r', encoding='utf-8') as f:
            content = f.read()
    except UnicodeDecodeError:
        with open(state['file_path'], 'r', encoding='cp1251', errors='ignore') as f:
            content = f.read()

    content_snippet = content[:4000]

    prompt = f"""
    Analyze the following text document. Return the answer STRICTLY in JSON format.
    Filename: {state['filename']}

    Extract 5-8 key tags that describe the document as concretely as possible.
    Prioritize SPECIFIC terms over generic ones:
      - topic / subject (e.g. "islam", "robotics", "diplomacy")
      - genre / document type (e.g. "biography", "novel", "meeting notes", "dictionary definition")
      - named entities: people, places, works, organizations
      - key concepts / scientific fields / technical terms
      - if fiction: subgenre (e.g. "science fiction", "short story", "play")

    Good examples:
      ["science fiction", "robots", "asimov", "short story", "robotics"]
      ["biography", "soviet history", "political leader", "politics"]
      ["dictionary", "language", "definition", "linguistics"]
      ["hamburger", "fast food", "cheeseburger", "recipe"]

    Bad examples (avoid vague tags):
      ["text"], ["document"], ["file"], ["notes"], ["content"]

    ALL TAGS MUST BE IN ENGLISH, lowercase, 1-4 words each.
    If the document is ambiguous, still output at least 3 concrete tags from the strongest signals.

    TEXT CONTENT:
    {content_snippet}

    Example output: {{"filename": "{state['filename']}", "tags": ["recipe", "food", "cooking", "italian", "pasta"]}}
    """

    try:
        response = ollama.chat(
            model='qwen2.5:7b',
            messages=[{
                'role': 'user',
                'content': prompt
            }],
            format='json',
            keep_alive="1h"
        )
        result_dict = json.loads(response['message']['content'])
        clean_tags = [tag.strip().lower() for tag in result_dict.get("tags", [])]
        return {"tags": clean_tags}

    except Exception as e:
        print(f"Error in node for {state['filename']}: {e}")
        return {"tags": ["error"]}


workflow = StateGraph(AgentState)
workflow.add_node("analyze", analyze_text_node)
workflow.add_edge(START, "analyze")
workflow.add_edge("analyze", END)
text_agent_app = workflow.compile()


def process_text_folder(folder_path: str):
    final_result = {}
    valid_extensions = ('.txt', '.md', '.csv', '.log')

    files = os.listdir(folder_path)

    for filename in files:
        if filename.lower().endswith(valid_extensions):
            full_path = os.path.join(folder_path, filename)

            initial_state = {
                "file_path": full_path,
                "filename": filename,
                "tags": []
            }

            final_state = text_agent_app.invoke(initial_state)
            final_result[final_state['filename']] = final_state['tags']

    json_output = json.dumps(final_result, indent=4, ensure_ascii=False)

    base_dir = os.path.dirname(os.path.abspath(__file__))
    output_file = os.path.join(base_dir, "text_results.json")

    if os.path.exists(output_file):
        try:
            os.remove(output_file)
        except PermissionError:
            print(f"[Warning] Could not delete {output_file}. It might be open in another program.")

    with open(output_file, "w", encoding="utf-8") as f:
        f.write(json_output)

    return json_output


if __name__ == "__main__":
    base_dir = os.path.dirname(os.path.abspath(__file__))
    test_folder = os.path.join(base_dir, "test_texts")

    if not os.path.exists(test_folder):
        os.makedirs(test_folder)
        print(f"Created folder {test_folder}. Put text files there!")

    print("Starting text folder processing via LangGraph...")
    final_json = process_text_folder(test_folder)

    print("\n--- FINAL JSON FOR ORCHESTRATOR ---")
    print(final_json)
    print(f"\n[Success] Result saved to {os.path.join(base_dir, 'text_results.json')}!")