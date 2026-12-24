"""Read-only audit reproductions. Uses synthetic prompts and a temporary credential file."""
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from prompt_studio_core import CredentialStore, remove_prompt_overlap
from prompt_studio_native_cache import merge_prompt

results = []
base = "(red hair, blue eyes:1.2)"
generated = "(red hair, smiling:1.2)"
results.append(dict(id="F01", source=base, generated=generated,
                    actual=remove_prompt_overlap(base, generated),
                    acceptance="preserve balanced syntax and the weighted group"))
base = "masterpiece"
generated = "masterpiece, cat"
results.append(dict(id="F02", source=base, generated=generated,
                    native=merge_prompt(base, generated, "append_end", "{{LLM}}"),
                    delta=remove_prompt_overlap(base, generated)))
results.append(dict(id="F03", source="{{LLM}}, {{LLM}}", generated="cat",
                    native=merge_prompt("{{LLM}}, {{LLM}}", "cat", "marker", "{{LLM}}")))
with tempfile.TemporaryDirectory() as directory:
    path = Path(directory) / "synthetic-credentials.json"
    original = "{broken"
    path.write_text(original, encoding="utf-8")
    store = CredentialStore(path)
    loaded = store.load()
    store.save("synthetic", "https://example.invalid", "synthetic-key")
    results.append(dict(id="F04", load_on_corrupt_file=loaded,
                        original_preserved=path.read_text(encoding="utf-8") == original))
print(json.dumps(results, ensure_ascii=True, indent=2))
