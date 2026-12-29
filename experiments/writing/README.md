# English spelling comparison

Run `.venv/bin/python experiments/writing/benchmark.py` from the repository root. The script uses a fixed synthetic list of 120 words. It computes the shortest path from an open lowercase spelling menu to each completed word, including its closing step. Both methods have the same whole-word completions and the full alphabet. Only the fragment ranking changes. No target is sent into the predictor.

| Suggestions | Last two letters | Full prefix |
| ---: | ---: | ---: |
| 5 | 4.38 | 4.16 |
| 15 | 3.93 | 3.75 |
| 35 | 3.63 | 3.42 |

These are theoretical minimum choices per word for the bundled sample. They exclude opening the menu and reviewing the final JSON. The sample can include dictionary entries and differs from earlier guest-chat trials.

A second exercise follows rendered links, intentionally visits 430, undoes it, resumes at 43 and reaches 437 euros. It prints exact completion, steps, corrections, human interventions and local elapsed time. The expected scripted result is one correction in nine choices without assistance. Timings cover local computation, excluding network and model latency.

Run `.venv/bin/python -m pytest -q tests/test_writing.py` for alternative prefetch paths, case, punctuation, decimals, resume, limits and menu compatibility. Record any separately authorized provider trial with its date, client mode and synthetic outcomes. Keep links, request IDs and text out of logs.
