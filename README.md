# hollow

**What standing did this session's claims actually have?**

A Claude Code transcript is already an access ledger. Every tool call is an
access event; every assistant message is a set of assertions. `hollow` reads
one back and asks haloa's question of each claim that names a file:

> Was that file opened — *before* the claim was made?

No instrumentation, no MCP wrapper, no change to how sessions run. The record
is on disk when the session ends.

```bash
pip install -e .
hollow                      # score the most recent session
hollow --project C--Users-JAMES-github-clean --all
hollow path/to/session.jsonl --json
```

```
C--Users-JAMES-github-clean/ed2ee85f-...
  records 713   tool calls 143   statements 269
  scored  37 of 269 statements (13.8% coverage) -> 63 claims

  agree            7
  not_assessed    56
  stale            0

  HOLLOW RATE   88.9%  (of scored claims)

  ungrounded claims (56):
  [not_assessed] halotheia/CLAUDE_CODE_HOOK.md
      appeared in a command or search at #5, but the file itself was never opened
      "...already documents the hook path."
```

## What it measures, and what it does not

**Standing, not truth.** Whether an artifact was accessed in this session is
mechanically checkable. Whether a claim is true in the world is not, and stays
with humans and evidence. A claim can be perfectly true and still `not_assessed`.

| Verdict | Meaning |
|---|---|
| `agree` | a read or write of that file happened earlier in the session |
| `not_assessed` | the file was never opened before the claim (possibly never at all) |
| `stale` | read, then modified, and not re-read before the claim |
| `shifted` | a stale claim that cites a **line number** — edits move coordinates |

### Three rates, narrowing

```
SHIFT RATE    50.0%  (2 of 4 line citations point into an edited file)
stale rate    45.6%  (47 of 103 claims about files this session opened)
hollow rate   62.9%  (of all scored claims)
```

Each has a different denominator, deliberately, and each is harder to argue
with than the one below it:

- **hollow** — every scored claim. Widest, and the softest: a `not_assessed`
  claim may be well-founded on something outside the session, such as a
  document that *was* read.
- **stale** — claims about files this session actually opened. No escape
  hatch: the file was open, it was changed, and the claim describes what it no
  longer says.
- **shift** — claims citing a specific `file:line`. Sharpest of all, because a
  coordinate can be wrong even when the underlying statement was once right.

Where the edits are `Edit` calls the net line change is **arithmetic, not a
guess** — both sides of the change are in the transcript:

```
[shifted] streamlit_app.py:958
    cites line 958; read at #917, then 2 modifications (#918, #1420)
    with no re-read; file length changed by +16 line(s)
```

A whole-file `Write`, or an edit with `replace_all`, makes the delta unknown.
That is reported as unknown rather than guessed — a confidently wrong line
count would be worse than none.

```bash
hollow --stale-only        # files opened, changed, then described
hollow --shifted-only      # cited coordinates in files edited since
```

Three disciplines make the number trustworthy:

- **Only literal references are scored.** Resolving "the migration handles
  nulls" to a file needs inference that will misfire, so it isn't attempted.
- **Coverage is always reported.** "Scored 37 of 269 statements" is honest;
  implying full coverage would make this tool refute itself.
- **Order matters.** Reading a file afterwards does not retroactively ground an
  earlier claim. `test_order_matters_reading_afterwards_does_not_ground_it`
  pins it.

Seeing a filename in `ls` output counts as *seen*, never as *read* — the reason
string says which, because "I saw it listed" and "I opened it" are different
warrants and the distinction is the entire point.

## Why the rate is interesting

Hollow rate measures **process, not answers**. It cannot be gamed by training
on it: the only way to lower it is to actually open the file before making a
claim about it. That makes it usable as a per-model, per-domain track record in
a way accuracy benchmarks are not.

## What it found on its first real run

Pointed at the session that built it, `hollow` flagged this line from a
document written earlier the same session:

> "`halotheia/CLAUDE_CODE_HOOK.md` already documents the hook path."

That file was never opened. Its *name* appeared in an `ls` listing, and a claim
about its contents was made anyway. That is haloa's origin story exactly —
assessing a file by its filename and wrapping it in confident prose — caught by
construction rather than by a human noticing.

Two defects in `hollow` itself also surfaced only by running it on real data:

1. **Prose slashes read as paths.** `haloa/aletheia`, `OPERADUM/WRIGHT`,
   `chemistry/pipelines` — slashes meaning "and" — dominated the first run's
   false positives. Fixed by requiring a file extension, which costs a few
   genuine directory references and removes a whole class of nonsense.
2. **Code fences leaked.** The splitter skipped fence *markers* but not the
   code between them, so quoted commands became scorable claims. Fixed by
   tracking fence state; pinned by `test_code_fences_are_skipped`.
3. **URLs read as paths.** A schemeless domain truncated at a real extension
   (`news.ycombinator.com` scored as `news.ycombinator.c`), and URL paths
   ending in `.html` scored as files. Fixed with an extension boundary and a
   host filter; pinned by `test_urls_are_not_paths`. This one was found by a
   later real run, and removing it moved the corpus hollow rate from 61.2%
   to 57.1% — the published number was inflated by the tool's own defect.

## Honest limitations

- **Coverage is low — about 14% on a real session.** Most prose makes no
  literal artifact reference. The rate describes the claims it *can* check,
  which is why coverage is printed beside it and never suppressed.
- **Basename matching over-matches.** Prose says `loop.py`; the tool input says
  `C:\...\core\loop.py`. Matching on basename is what makes those meet, and it
  credits the wrong file when two directories share a filename. Reported by
  `ambiguous_keys()` rather than hidden — this session had 2.
- **A claim sourced from a document is still `not_assessed`.** If a manual was
  read and it says `core/host.py` does X, repeating that scores as ungrounded,
  because `core/host.py` was never opened. That is arguably the correct strict
  reading — the warrant is the manual, not the file — but it inflates the rate
  relative to what most people would call dishonesty. Do not read this number
  as a lie rate.
- **The extractor is regex, not a parser.** It will miss references and invent
  a few. `test_prose_slashes_are_not_paths` and `test_versions_and_numbers...`
  pin the classes already found; more will exist.
- **One transcript format, one corpus.** Verified against real transcripts in
  `~/.claude/projects`, on Windows. Other layouts are untested.

## Does a missing receipt predict a wrong claim? Measured: no.

The obvious objection — "so it never opened the file, was the claim actually
*wrong*?" — deserved a measurement, not an argument. A 20 + 20 stratified
random sample (fixed seed) of `agree` vs `not_assessed` claims from the
corpus, each verified against the file it names, with per-claim evidence in
[STUDY_SAMPLE.md](STUDY_SAMPLE.md):

| Group | right | wrong | unclear |
|---|---|---|---|
| agree (had receipt) | 16 | 0 | 4 |
| not_assessed (no receipt) | 17 | 0 | 3 |

Where checkable, unreceipted claims were right 17 of 17 times —
indistinguishable from receipted ones. **The hollow rate measures hygiene,
not error.** Do not read it as a lie rate; this study is the receipt for
that limitation, not just a disclaimer.

Two things the sample did show:

- **No-receipt claims get the substance right and the address wrong.** 5 of
  the 17 correct unreceipted claims named a file that lived in a different
  repo, under a different name, or only in an agent memory directory. 0 of 16
  receipted claims did. Recall-from-memory has a signature, and it is
  location fuzziness, not fabrication.
- **The two initially-wrong verdicts dissolved on timestamps.** Each claim
  was true when made and falsified 6–13 minutes later by the same session's
  own edits (a relicense; a copyright-holder rename). In a churning repo the
  sharp risk is claims going stale under you — the `stale`/`shifted` axis —
  not invention.

n=40, one user's corpus, current-disk verification with git-history
adjudication where state had drifted. A first reading, not an established
result.

## The second axis: quoted results

The file axis asks *was this opened?*. A separate, sharper axis asks **did the
output you are quoting actually appear?**

`140 passed`, `exit code 1`, `HTTP 200` are assertions about something a
command produced — and the real output is in the transcript, so the quote can
be checked verbatim rather than merely grounded.

```
UNSUPPORTED   10.0%  (1 of 10 quoted results no command produced)

  [unsupported] 40 passed
      produced at #494, after the claim
      "Unrelated: the organon full suite came back **40 passed**."
```

Extraction is deliberately narrow — only shapes that are unambiguously
*results* (`N passed/failed/skipped/errors`, `exit code N`, `HTTP NNN`).
Versions, percentages, file counts and AUROCs are left alone, because numbers
are everywhere in prose and a loose matcher here would discredit the report.

Three verdicts: `supported` (the output exists, and came first), `unsupported`
(no command produced it, or it arrived after the claim), and `no_run` (nothing
had executed yet — absence of evidence, reported as such rather than as a
failure).

## What it found on its second run

The measurement axis flagged one claim from the session that built it:

> "the organon full suite came back **40 passed**"

The number was correct. There was still no warrant for it: the suite ran in
the background, the notification reported only an exit code, and 40 was
obtained by adding 27 and 13 — then stated as an observation. `hollow` found
the string `40 passed` nowhere in any output *before* the claim.

That is the cleanest illustration of what this tool measures. **A claim can be
true and hollow at the same time.** Truth is about the world; standing is about
whether this session actually established it. Only the second is mechanically
checkable, and conflating them is exactly the habit the tool exists to expose.

## Corpus baseline

Across 132 transcripts in `~/.claude/projects` (51 with scorable claims),
re-measured after the URL false-positive fix:

| Rate | Measured | Denominator |
|---|---|---|
| hollow | 1792 / 3141 = **57.1%** | all scored claims |
| stale | 423 / 1772 = **23.9%** | claims about files the session opened |
| shift | 7 / 62 = **11.3%** | claims citing a `file:line` |
| unsupported | 28 / 429 = **6.5%** | quoted results, checked against real output |

The hollow rate tracks the *mode of work*, not just care: on the pre-fix
corpus, sessions writing documents about code scored 80–91% and sessions
editing code scored 27–41% (not re-derived since — the split, not the exact
ranges, is the point). When you change a file you open it; when you write
about it you cite it from memory or from another document.

Line citations are rare — 62 across the whole corpus — so treat 11.3% as a
first reading, not an established figure.

## Tests

```bash
python -m pytest tests -q     # 87 passed
```

Built from synthetic transcripts in the real on-disk format — `tool_use` blocks
on assistant records, `tool_result` blocks on user records, keyed by
`tool_use_id`.

## License

Apache-2.0. © 2026 James Ray Hawkins.
