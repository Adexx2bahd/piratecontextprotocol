# Desktop memory navigation experiments

These are repeatable synthetic tests for [Freebotter](../../docs/freebotter/README.md#find-the-right-memories). They separate three questions. Did the right sources appear? Did a reader open them? Did it copy their contents correctly?

## How the next GETs are chosen

An app session builds a [local index](../../src/pcp/desktop_relevance.py) from active, granted note texts and their selected metadata. Local discovery before sharing uses the active workspace. Only the owner can choose the share. A session read never expands that selection. A verified collaborative addition is visible to the reviewer only when collaboration is on.

1. Score words using a [BM25-style weighting](https://www.emerald.com/ftinr/article-abstract/4/1-2/1/1326508/The-Probabilistic-Relevance-Framework-BM25-and?redirectedFrom=fulltext) based on rarity, term frequency and document length. Give weight to literal phrases, recurring identifiers, explicit note references and relevant note types. Exact number search keeps digits, signs and decimal groups together.
2. Compare local multilingual vectors. For long records also compare individual passages and downweight boilerplate. This limits the effect of a repeated heading or a long unrelated introduction. Excerpts always come from the source. When displaying a ranked excerpt, whitespace may be collapsed. **CHECK VALUES** keeps quotations verbatim.
3. Follow the active link's reading path. The most recent four records contribute with weights starting at 1 and falling by a factor of 0.66. A short personalized PageRank walk can expose sources connected by rare terms or explicit references. [HippoRAG](https://arxiv.org/abs/2405.14831) is a reference for graph-based retrieval. Here the graph is formed directly from the selected records. When multiple projects lead to the same summary, use terms distinguishing the project the reader came from.
4. Exclude visited and already covered records, skip exact duplicates and reduce the rank of very similar evidence using a [diversity penalty inspired by MMR](https://blog.langchain.dev/content/files/~jgc/publication/the_use_mmr_diversity_based_ltmir_1998.pdf). Return five suggestions per page. For multi-word searches without a literal hit, the first three direct results remain in place. Two extra results can come from the top match. This does not mark a record as read.
5. Topic links favor terms that divide the available evidence into useful subsets. The score uses the entropy of each split and suppresses nearly identical subsets. This is a retrieval heuristic. It does not infer a user's private beliefs or train on personal notes.

The [navigation state](../../src/pcp/desktop_memory.py) belongs to one opaque, expiring link. A second tab or prefetch cannot move another branch's cursor. A grouped read has no privileged last item. A verified write invalidates the affected index. Old continuations and grouped evidence must be reopened if the selection changed. The read paths track up to 48 prior or covered IDs per list, with no global cross-chat history.

## Reproduce the retrieval checks

Run these commands at the repository root with an activated Python 3.12 environment. The model file is already included in the repository.

```sh
python -m pip install -e '.[dev]'
python -m pytest -q tests/test_desktop_memory.py
python experiments/memory/evaluate.py
python experiments/memory/paths.py
python experiments/memory/passages.py --baseline
python experiments/memory/passages.py
python experiments/memory/navigation.py
python experiments/memory/entry.py
python experiments/memory/visibility.py
```

The following results are from the December 29, 2026 test run, local time in Berlin. Every workspace was disposable. The questions, notes and labels are synthetic. These small suites were inspected during development and do not estimate the success rate on a user's real library.

| Test | Comparison | Current result |
| --- | --- | --- |
| [36 development tasks](pairs.tsv), 108 records, one target each | Word and reference matching placed 14 targets in the first five | 36 of 36 with the local multilingual table |
| [24 more tasks](holdout.tsv), 96 records, two targets each | Word and reference matching found 22 of 48 | 45 of 48 from an open note, both targets in 21 tasks |
| Same tasks with a natural-language query only | 28 of 48 with direct hybrid search | 33 of 48 after expanding the strongest match |
| [32 paths through shared summaries](paths.tsv), with explicit references | 0 of 32 first when scoring the last note alone | 31 of 32 first with the reading path |
| Same 32 paths without explicit references | 6 of 32 first with only the last note | 24 of 32 first with the reading path |
| Evidence inside long meeting minutes | 8 of 48 retrieved, 7 in the excerpt | 45 of 48 retrieved and visible in the excerpt |
| Second supporting record after opening a long note | 13 of 48 without passage matching | 46 of 48 with passages and the earlier entry, 33 with the long note alone |

The paths test changes the arrival branch while keeping the middle record fixed. In the linked test, many other records point at that same middle record. A last-note-only method strongly favors those backreferences. The minutes test inserts the same 48 short pieces of evidence among repeated unrelated paragraphs. Changing the paragraph seed to 20732 gave the same counts. It does not measure arbitrary PDFs or file contents.

### How many requests?

[The path-length test](navigation.py) begins after the relevant note is already open. It walks real HTML links on the loopback server and **knows the expected source IDs**. Returning to the list and opening the two records took 5.50 additional GETs on average. Following suggestions, using **READ TOGETHER** and falling back to the list took 1.58. These counts describe the available paths with ideal selection. They exclude finding the first note and do not measure a particular provider's speed.

[The entry test](entry.py) has no known starting record. Each case opens the root and supplies the natural-language question through the issued search template. The harness encodes the query. A group read recovered 33 of 48 full sources with at most three GETs including the root. Opening the first match and then reading its group recovered 35 of 48 with at most four. Two searches returned no suggestions. A reader without direct GET support can instead use the spelling and **LOOK UP** links, at additional cost.

### Can the reader stop on the current page?

The [visibility test](visibility.py) counts a source when the returned HTML contains the **entire text** under the correct record ID. This includes exact **FULL** rows and unclipped entry summaries. An **EXCERPT** earns no credit even if it quotes the answer. The other entry and path tests above require opening the source or a group. The figures therefore answer different questions.

Each column below follows a fixed policy on the same 24 tasks. The first GET opens a known relevant note. The two middle strategies each issue one additional GET. The last opens one excerpt directly, groups several, or stops when all rows are complete. Action selection never uses the two expected source IDs.

| Selection | First page only | Then RELATED 1 | Instead READ TOGETHER | Expand excerpts as needed | Mean GETs with expansion |
| --- | ---: | ---: | ---: | ---: | ---: |
| 96 short notes | 45/48 | 46/48 | 45/48 | 45/48 | 1.00 |
| 48 of 96 records extended, sampled without labels | 21/48 | 34/48 | 45/48 | 45/48 | 1.92 |
| All 48 target records extended | 0/48 | 18/48 | 45/48 | 45/48 | 2.00 |

With the mixed selection, expanding excerpts returned both sources in 21 tasks. It also exposed 83 complete records outside the target pairs, including each starting note. The mean HTML response total grew from 4,790 to 14,952 bytes. When several partial records matter, a single group read can save requests, at a cost in context. A chat that already has the evidence can stop.

Starting from the root with a search question instead, 18 of 48 mixed sources were visible after the first two GETs. Opening the first match and then its group when available brought this to 40 in at most four GETs. These are counts of text delivered to the reader. They cannot establish whether a model understands the evidence.

## Optional model trials

The application ships no generative language model. For the trials only, use a separate environment with the editable development install and `llama-cpp-python==0.3.38`. Supply local GGUF files from [Qwen3 1.7B Q8_0](https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/tree/90862c4b9d2787eaed51d12237eafdfe7c5f6077) or [Qwen3 4B Instruct 2507 Q4_K_M](https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/tree/a06e946bb6b655725eafa393f4a9745d460374c9). The loader checks the exact file hashes. The tests use four CPU threads, greedy decoding and constrained outputs. Results can vary with platform and inference runtime.

```sh
python experiments/memory/agent.py --weights "$MODEL" --policy static
python experiments/memory/agent.py --weights "$MODEL" --policy trail
python experiments/memory/entry.py --weights "$MODEL"
python experiments/memory/agent_answers.py --weights "$MODEL" --structured
python experiments/memory/agent_answers.py --weights "$MODEL" --structured --check-values
python experiments/memory/agent_answers.py --weights "$MODEL" --structured --offer-check --seed 347109
python experiments/memory/agent_actions.py --weights "$MODEL" --policy labels
python experiments/memory/agent_actions.py --weights "$MODEL" --policy keys
python experiments/memory/agent_direct.py --weights "$MODEL" --policy percent
python experiments/memory/agent_direct.py --weights "$MODEL" --policy review
python experiments/memory/workflow.py --weights "$MODEL" --next-weights "$SECOND_MODEL"
```

The harness opens the URLs and keeps credentials out of model context. It supplies text projections of the returned pages. The model chooses among offered actions. This setup cannot measure whether a guest webchat will open the URL. No external chatbot, provider login or provider API is required.

| Offline reader | Fixed first menu, two decisions | Recomputed menu, two decisions |
| --- | --- | --- |
| Qwen3 1.7B | 38 of 48 sources, both in 14 of 24 tasks | 42 of 48 sources, both in 18 tasks |
| Qwen3 4B | 43 of 48 sources, both in 19 of 24 tasks | 46 of 48 sources, both in 22 tasks |

These comparisons start on the same relevant note for each task. The next menu can introduce evidence missing from the first five. Starting instead with only the entry link and the natural-language task, the 4B reader obtained 35 of 48 full sources in at most four GETs. It also opened 60 other records. A short path can still transfer unnecessary content.

The [decision test](agent_answers.py) randomizes the labels, amounts and identifiers in 90 records. It starts at the relevant brief and permits one more GET. With structured output and seed 552940, the 4B reader copied all 14 approved amounts and codes, 13 correct source IDs and correctly abstained on all four pending decisions. A fixed extra GET to **CHECK VALUES** yielded 18 fully correct answers. With a new seed, 347109, and a free choice to use **CHECK VALUES**, the model answered all 18 correctly and never chose that control. A forced verification result cannot establish an autonomous preference. A smaller 1.7B reader correctly reported 10 amount/code pairs and 7 complete approvals in the initial structured test.

### Limits of GET writing

The link renderer and the offline model are tested separately. The [link trial](agent_actions.py) attempts three exact saves and one draft within 22 decisions per task. The 4B reader repeated individual letters or digits and completed none with the original label projection. Projecting one-character controls as keys yielded one correct numeric draft and no correct saves. The controlled browser tests follow the correct links directly. Verified browser behavior does not imply autonomous spelling by a language model.

In the [direct test](agent_direct.py) the 4B model supplied four of six correct percent-encoded arguments. Separating the intent question from JSON extraction and encoding in the harness produced six exact transfers with verified receipts. In one of two negative controls it misread an instruction inside file data as a request to save. The harness rejected this before executing a GET. The actual relay cannot observe user intent. Keep untrusted material read-only. Receipt checks prove the operation and returned data, not the user's wishes.

[The cross-chat test](workflow.py) uses a new project and a withheld decision. The first model chooses the starting note and a follow-up, then extracts the amount, code and ID. The harness blocks a wrong answer before applying a typed decision, verifies the receipt, closes the old session, reopens the project and shares only the new note. A fresh reader receives no prior conversation.

## Offline model resource

[The encoder](../../src/pcp/desktop_vectors.py) uses a four-bit derivative of [MinishLab blink-multilingual-64M](https://huggingface.co/minishlab/blink-multilingual-64M/tree/6107aafa513a61d25f7604a2f392f1c0caeca0c9) from [Model2Vec](https://github.com/MinishLab/model2vec). See the [MIT notice](../../desktop/legal/memory-model.txt). The app checks the hash before use. If the file is absent or invalid, lexical, reference and exact matching still work. The server wheel does not contain the table.

To verify the checked-in table, place the pinned `tokenizer.json` and `model.safetensors` in one temporary folder and run the [converter](../../desktop/tools/quantize_memory.py) with that folder and a new output file. Both inputs are hash-checked. No training or network request is performed by the converter.

```sh
python desktop/tools/quantize_memory.py "$SOURCE_DIR" "$TEMP_DIR/blink.q4"
cmp "$TEMP_DIR/blink.q4" desktop/models/blink.q4
```

The table holds 250,000 token vectors of dimension 256. The packaged file is 34,717,744 bytes. SHA-256 is `56e0466d36a58920499c9e2907f586be26cd30fb79a64dffebfd20919545a07e`.
