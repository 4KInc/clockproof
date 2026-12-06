# Plain-language explanation (optional)

`tools/cp-explain.py` adds a few sentences to the buyer's certificate explaining
the verified result in the buyer's language. A small open-weight model writes
them on the buyer's own computer. The model never decides anything: the verdict
comes from the verifier, and anything the model writes that cannot be traced to
the verifier's facts is thrown away.

```sh
tools/cp-explain.py chain.bin --db registry.sqlite --lang de --html certificate.html
```

## Model

| | |
|---|---|
| Model | Qwen3-4B (Qwen team), the official GGUF release `Qwen/Qwen3-4B-GGUF`, revision `bc640142c66e1fdd12af0bd68f40445458f3869b` |
| Licence | Apache-2.0 |
| File | `Qwen3-4B-Q4_K_M.gguf`, 2,497,280,256 bytes, SHA-256 `7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5` |
| Quantisation | Q4_K_M (4-bit, k-quant) |
| Runtime | llama.cpp 1.1.1 (build 12977, commit 1579b0254), `llama-completion` |
| Settings | `--offline`, temperature 0, seed 0, context 4096, at most 400 tokens; thinking disabled (empty `<think>` block) |

The model file is not in the repository. Download it once into `build/models/`
and check the hash:

```sh
mkdir -p build/models && curl -L -o build/models/Qwen3-4B-Q4_K_M.gguf \
  https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/bc640142c66e1fdd12af0bd68f40445458f3869b/Qwen3-4B-Q4_K_M.gguf
shasum -a 256 build/models/Qwen3-4B-Q4_K_M.gguf
brew install llama.cpp
```

No network calls at run time: the script makes none, and `llama-completion` runs
with `--offline` on a local file. Without the model or llama.cpp, the script uses
the template (below) and says so.

## Grounding

1. **Facts only.** The verifier (`cp-certificate.py`) extracts the facts: the
   verdict and its reason, the odometer at the last record, the registry's anchor,
   which records are signature-only, metres driven but not counted, refused writes,
   power losses and the serious events. Each fact is tagged with the record seqs it
   comes from. The model sees these lines and nothing else: no chain, no key, no
   device ID.
2. **Citations.** The prompt asks for one sentence per required fact, each ending
   with `[seq N]`. A one-shot example, made from a fixed synthetic result, shows
   the form.
3. **Checker.** The output is rejected if:
   - any sentence has no citation, or cites a seq not in the facts;
   - any number in a sentence does not appear in a fact that sentence cites
     (decimal point or comma both accepted; nothing is rounded);
   - a number is written as a word (English or the requested language), which
     could not be checked;
   - the verifier's verdict word is missing, or another verdict word appears;
   - a required fact (verdict, odometer, registry status, metres not counted,
     refused writes) is not cited at all;
   - a language other than English was requested and the text reads as English;
   - it is empty or over 2,000 characters.
4. **Fallback.** On any failure the model's text is discarded and a deterministic
   template is shown instead, in English, German, French, Polish, Italian or
   Spanish (other languages fall back to the English template). The template
   passes the same checker; the tests confirm that for every scenario and language.
5. **Log.** Every run appends one JSON line (default `build/explain/explain-log.jsonl`):
   the facts, the prompt hash, the model's raw output, the checker's findings, the
   template, and which one was shown.
6. **Labels.** On the certificate the text sits under the verdict, the checks and
   the registry. Model text is labelled "AI-generated explanation of the verified
   facts above"; the fallback is labelled as the template, with the reason.

## What the checker cannot catch

It checks numbers, record references, the verdict word, coverage and language.
It does not understand meaning. A sentence can cite the right records with the
right numbers and still paraphrase badly (in one logged run the model attached
"in signed episodes" to the refused-write count). The prompt forbids judging or
reassuring ("the problem was resolved"), but only a reader can confirm that. That
is why the verdict and the facts are always shown above the explanation, and why
the explanation never feeds back into anything.

The template translations were written for this demonstrator and have not been
reviewed by native speakers.

## Measured

`results/f-explain.txt`: runs on the Pi's genuine, restored (`ROLLBACK`) and
forked chains and on the host demo chain, in six languages, with the checker's
findings. Four of the six used the model's text; two fell back: German cited a
true number against the wrong record, and French spelled numbers out. Each run
took about 4 to 6 s on an Apple M1 Max, model loading included.

`tools/test_explain.py`: the five scenarios from the brief (clean, blocker
episode, scaled feed, rollback, tampered) and deliberately wrong outputs (wrong
number, right number on the wrong record, unknown seq, uncited sentence, another
verdict, spelled-out number, wrong language, dropped fact, empty), each caught.
With `CP_TEST_MODEL=1` it also runs the real model over the five scenarios in
English and German; on 2026-12-06 all ten passed the checker.
