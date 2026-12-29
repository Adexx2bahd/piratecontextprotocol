"""Local retrieval over one explicit selection.

Term statistics, graph edges, embeddings and passage excerpts are scoped to that
selection. All history is supplied by the particular link being followed. Reading
a sibling branch or prefetching pages cannot change another branch's next links.
"""

from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from heapq import nlargest

from pcp.desktop_vectors import similarity, vectors

_STOP = frozenset(
    """
    a about after all also am an and any are as at be been before both but by can could did do does for
    from had has have he her here him his how i if in into is it its just like me more my no of on one
    or our out please she should so some than that the their them then there these they this to up us
    was we were what when where which who will with would you your note notes project projects see
    ab aber als am an auch auf aus bei bis bitte das dass dem den der des die diese dieser diesem
    doch durch ein eine einer einem einen eines er es für haben hat haben ich im in ist ja kann
    können man mein meine mit mir mich nach noch oder sich sie sind soll so um und unser unsere uns
    vom von vor war was welche wer wie wir wo zu zum zur über wird wurde werden du dein deine hat
    wäre wann wenn sein notiz notizen projekt projekte beim kannst einen einer
    """.split()
)
_WORD = re.compile(r"[#@]?[^\W_]+(?:[./_-][^\W_]+)*", re.UNICODE)
_PREFIX = re.compile(r"[#@]?[^\W_][\w./-]*$")
_REFERENCE = re.compile(r"(?<!\w)note\.([1-9][0-9]{0,17})(?!\w)", re.I)
_TERM_LIMIT = 192
_MAX_NEIGHBORS = 24
_MAX_PASSAGES = 3072
_LONG_RECORD = 384
_INTENTS = {
    "decision": frozenset(
        "decision decisions decide agreed approved approval final beschluss entscheidung genehmigt freigabe beschlossen".split()
    ),
    "preference": frozenset(
        "preference preferences likes prefer prefers favourite favorite vorlieben präferenz bevorzugt lieber".split()
    ),
    "next": frozenset(
        "next action actions tasks todo pending follow-up schritte nächstes aufgaben offen erledigen".split()
    ),
}
_EVIDENCE = frozenset(
    "reference references confirmation tracking receipt identifier code evidence proof number beleg belege referenz nachweis nummer bestätigung kennung".split()
)


def _fold(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _clean(value):
    return " ".join(value.split())


def _literal_offset(text, phrase):
    """A number fragment is not evidence for the requested whole value."""
    if not phrase:
        return -1
    if not any(c.isdigit() for c in phrase):
        return text.find(phrase)
    # Check edges on the normalized text, including decimal separators.
    start = 0
    while (start := text.find(phrase, start)) >= 0:
        end = start + len(phrase)
        if not (
            (start and text[start - 1].isalnum())
            or (end < len(text) and text[end].isalnum())
            or (start and text[start - 1] in "+-−" and phrase[0].isdigit())
            or (start >= 2 and text[start - 1] in ".,:/" and text[start - 2].isdigit())
            or (end + 1 < len(text) and text[end] in ".,:/" and text[end + 1].isdigit())
            or (start >= 2 and text[start - 1] in "_-/" and text[start - 2].isalnum())
            or (end + 1 < len(text) and text[end] in "_-/" and text[end + 1].isalnum())
        ):
            return start
        start += 1
    return -1


def _literal_match(text, phrase):
    return _literal_offset(text, phrase) >= 0


def _original_offset(text, position):
    """Map a case-folded position back to an offset in the displayed note."""
    if position <= 0 or len(_fold(text[:position])) == position:
        return position
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi) // 2
        if len(_fold(text[:mid])) < position:
            lo = mid + 1
        else:
            hi = mid
    return lo


@dataclass(slots=True, repr=False)
class Features:
    text: str
    normalized: str
    terms: Counter
    labels: dict
    identifiers: set
    names: set
    references: set
    vector: tuple


def _features(text, model):
    terms = Counter()
    labels = {}
    codes, names = set(), set()
    for i, raw in enumerate(_WORD.findall(text)):
        token = _fold(raw)
        if token in _STOP or len(token) > 80 or _REFERENCE.fullmatch(token):
            continue
        if token.isdigit():
            if len(token) < 3:
                continue
            if len(token) >= 6:
                codes.add(token)
        elif token.startswith(("#", "@")) or any(c.isdigit() for c in token) or re.search(r"[./_-]", token):
            codes.add(token)
        elif len(token) < 2:
            continue
        elif (i and raw[0].isupper()) or raw.isupper():
            names.add(token)
        labels.setdefault(token, raw)
        terms[token] += 1
        if token.startswith(("#", "@")):
            plain = token[1:]
            labels.setdefault(plain, raw[1:])
            terms[plain] += 1
    if len(terms) > _TERM_LIMIT:
        # Keep identifiers as well as frequent terms. Literal search still
        # checks the entire original text, including the last line.
        terms = Counter(dict(nlargest(_TERM_LIMIT, terms.items(), key=lambda p: (p[0] in codes, p[1]))))
        labels = {key: labels[key] for key in terms}
        codes.intersection_update(terms)
        names.intersection_update(terms)
    # Include the tail of long records where a conclusion is often recorded.
    passage = _REFERENCE.sub(" ", text)
    if len(passage) > 1200:
        passage = passage[:800] + " " + passage[-400:]
    return Features(
        text,
        _fold(_clean(text)),
        terms,
        labels,
        codes,
        names,
        set(_REFERENCE.findall(text)),
        model.encode(passage) if model else (),
    )


@dataclass(frozen=True, slots=True, repr=False)
class Match:
    key: str
    score: float
    reason: str
    snippet: str


@dataclass(frozen=True, slots=True, repr=False)
class _Signal:
    value: float
    terms: tuple[str, ...]
    direct: bool
    related: bool
    passage: str = ""


def _chunks(text):
    """Short, contiguous passages. Don't join unrelated rows or sections."""
    for line in text.splitlines():
        line = _clean(line)
        if len(line) < 8:
            continue
        if len(line) <= 210:
            yield line
            continue
        group = ""
        for sentence in re.split(r"(?<=[.!?。！？])\s+", line):
            if group and len(group) + len(sentence) >= 210:
                yield group
                group = ""
            while len(sentence) > 210:
                end = sentence.rfind(" ", 160, 210)
                end = end if end >= 0 else 210
                yield sentence[:end]
                sentence = sentence[end - 36 :]
            group = (group + " " + sentence).strip()
            if len(group) >= 64:
                yield group
                group = ""
        if group:
            yield group


def _shortlist(text, count):
    chunks = Counter(_chunks(text))
    if len(chunks) <= count:
        return list(chunks)
    # Keep coverage across the document. Prefer specific and non-repeated
    # paragraphs in each section over repeated headers and calendar boilerplate.
    parts = list(chunks)

    def content(phrase):
        words = {_fold(w) for w in _WORD.findall(phrase)} - _STOP
        return (len(words) + 2 * any(c.isdigit() for c in phrase)) / chunks[phrase]

    return [
        max(parts[i * len(parts) // count : (i + 1) * len(parts) // count], key=content) for i in range(count)
    ]


def _excerpt(text, terms, phrase, limit=210):
    single = _clean(text)
    if len(single) <= limit:
        return single
    best, where = -1, 0
    phrase = _fold(phrase).strip()
    folded = _fold(single)
    for term in (phrase, *terms):
        if term and (pos := _literal_offset(folded, term)) >= 0:
            best, where = _original_offset(single, pos), len(term)
            break
    if best < 0:
        return single[:limit].rstrip() + " …"
    left = max(0, min(best - max(24, (limit - where) // 3), len(single) - limit))
    return (
        ("… " if left else "")
        + single[left : left + limit].strip()
        + (" …" if left + limit < len(single) else "")
    )


def _passage(text, signals, terms, phrase, model, limit=210, focus=""):
    """Choose one continuous excerpt. Preserve context around facts and identifiers.

    The start of a long record often repeats a heading. Compare topical windows
    with the tail and sentence boundaries. Never assemble a new statement or
    classify its truth from the ranking.
    """
    single = _clean(text)
    if len(single) <= limit:
        return single
    if focus and (not phrase or _literal_match(_fold(focus), _fold(phrase))):
        pos = single.find(focus)
        if pos >= 0:
            return ("… " if pos else "") + focus + (" …" if pos + len(focus) < len(single) else "")
    folded = _fold(single)
    starts = {0, len(single) - limit}
    for token in (_fold(phrase), *terms[:3]):
        if not token:
            continue
        for pos in (folded.find(token), folded.rfind(token)):
            if pos >= 0:
                starts.add(max(0, min(pos - 48, len(single) - limit)))
    sentences = [m.end() for m in re.finditer(r"(?<=[.!?])\s+", single)]
    if sentences:
        for start in sentences[:: max(1, len(sentences) // 5)][:5]:
            starts.add(min(start, len(single) - limit))
    best = -1
    result = ""
    for start in sorted(starts):
        end = start + limit
        if start and single[start - 1].isalnum() and single[start].isalnum():
            space = single.find(" ", start, start + 35)
            if space >= 0:
                start = space + 1
        if end < len(single) and single[end - 1].isalnum() and single[end].isalnum():
            space = single.rfind(" ", end - 35, end)
            if space >= 0:
                end = space
        body = single[start:end]
        normalized = _fold(body)
        if phrase and not _literal_match(normalized, _fold(phrase)):
            continue
        common = sum(1 / (i + 1) for i, t in enumerate(terms) if t in normalized)
        vector = model.encode(body, max_tokens=72) if model else ()
        dense = max((weight * similarity(src.vector, vector) for _, src, weight in signals), default=0)
        # A reference or quantity adds evidence. Repeating the same words
        # throughout an introduction should not increase that contribution.
        facts = len(set(re.findall(r"\b[\w-]*[0-9][\w-]*\b", normalized)))
        score = 0.5 * common + 0.5 * dense + 0.11 * min(3, facts)
        if score > best:
            best = score
            result = ("… " if start else "") + body.strip() + (" …" if end < len(single) else "")
    return result or _excerpt(single, terms, phrase, limit)


def _overlap(a, b):
    # A high overlap penalizes repeated evidence, but an amount or date
    # changing in an otherwise similar decision must remain discoverable.
    if a.normalized == b.normalized:
        return 1.0
    sets = a.terms.keys(), b.terms.keys()
    lexical = len(sets[0] & sets[1]) / max(1, len(sets[0] | sets[1]))
    return min(0.98, max(lexical, similarity(a.vector, b.vector)))


class MemoryIndex:
    """Hybrid retrieval and a short personalized walk over local evidence."""

    def __init__(self, selection, *, semantic=True, metadata=None, passages=True):
        self.model = vectors() if semantic and selection else None
        self.kinds = {
            key: v["kind"]
            for key, v in (metadata or {}).items()
            if key in selection and v.get("kind") in _INTENTS
        }
        self.docs = {key: _features(text, self.model) for key, text in selection.items()}
        self.postings = defaultdict(list)
        self.edges = defaultdict(set)
        self.average = (
            sum(sum(doc.terms.values()) for doc in self.docs.values()) / max(1, len(self.docs)) or 1
        )
        for key, doc in self.docs.items():
            for term in doc.terms:
                self.postings[term].append(key)
            for ref in doc.references & self.docs.keys():
                if ref != key:
                    self.edges[key].add(ref)
                    self.edges[ref].add(key)
        n = len(self.docs)
        self.idf = {
            term: math.log1p((n - len(ids) + 0.5) / (len(ids) + 0.5)) for term, ids in self.postings.items()
        }
        self.length = {
            key: 1.2 * (0.45 + 0.55 * sum(doc.terms.values()) / self.average)
            for key, doc in self.docs.items()
        }
        self._neighbors = {}
        self._vocabulary = None
        self._subjects = {}
        self._sections = self._section_index() if passages and self.model else {}

    def _section_index(self):
        """Bounded multi-vector retrieval for long notes in this selection only."""
        long = [key for key, doc in self.docs.items() if len(doc.text) >= _LONG_RECORD]
        if not long:
            return {}
        limit = min(32, _MAX_PASSAGES // len(long))
        if limit < 2:
            return {}
        parts = {k: _shortlist(self.docs[k].text, limit) for k in long}
        occurrences = Counter(part for choices in parts.values() for part in choices)
        cache = {}
        result = {}
        for key, choices in parts.items():
            # Repeated wording across many notes rarely identifies the current
            # subject. Still use the document representation and literal matches.
            rare = [p for p in choices if occurrences[p] <= max(2, len(long) // 5)]
            candidates = rare or choices
            if rare and len(rare) < len(choices):
                # The same template also distorts the next lookup *from* a
                # record. Retain all references and the original identity.
                subject = _features(" ".join(rare), self.model)
                doc = self.docs[key]
                if subject.vector:
                    subject.references = doc.references
                    subject.normalized = doc.normalized
                    self._subjects[key] = subject
            for phrase in candidates:
                if phrase not in cache:
                    cache[phrase] = self.model.encode(_REFERENCE.sub(" ", phrase), max_tokens=64)
            result[key] = [(p, cache[p]) for p in candidates if cache[p]]
        return result

    def _anchor(self, key, prior):
        source = self._subjects.get(key, self.docs[key])
        parts = self._sections.get(key, ())
        if not prior or not prior.vector or len(parts) < 2:
            return source
        # A long work log can cover different projects. Preserve the subject
        # of the preceding GET when one passage is a clear semantic match.
        first, second = nlargest(2, ((similarity(v, prior.vector), p) for p, v in parts))
        if first[0] < 0.26 or first[0] - second[0] < 0.05:
            return source
        focus = _features(first[1], self.model)
        focus.references = source.references
        return focus

    def _weight(self, source, term):
        return self.idf.get(term, 0) * (
            2.2 if term in source.identifiers else 1.25 if term in source.names else 1
        )

    def _signal(self, key, source, *, source_id=None):
        target = self.docs[key]
        outgoing = key in source.references
        incoming = source_id is not None and source_id in target.references
        shared = source.terms.keys() & target.terms.keys()
        if shared:
            shared = sorted(shared, key=lambda term: (-self._weight(source, term), term))
            # BM25 term saturation and document-length normalization, followed
            # by a bounded transform so lexical and dense scores can mix.
            norm = self.length[key]
            score = sum(
                self._weight(source, t) * 2.2 * target.terms[t] / (target.terms[t] + norm)
                for t in shared[:10]
            )
            lexical = 1 - math.exp(-score / 5.0)
        else:
            lexical = 0
            shared = []
        semantic = max(0, similarity(self._subjects.get(key, target).vector, source.vector))
        passage = ""
        if key in self._sections and source.vector:
            penalty = 0.016 * math.log2(len(self._sections[key]) + 1)
            for part, vector in self._sections[key]:
                part_score = similarity(vector, source.vector) - penalty
                if part_score > semantic:
                    passage, semantic = part, part_score
                elif not passage and key in self._subjects and len(self._sections[key]) == 1:
                    passage = part
        same_id = bool(source.identifiers & target.identifiers)
        # A rare, capitalized name recurring as the subject of a new note
        # is a stronger anchor than an incidental noun. Explicit codes win
        # even when an almost identical paragraph is about another record.
        subject = any(
            t in source.names
            and len(self.postings[t]) <= max(3, len(self.docs) * 0.10)
            and target.normalized.startswith(t + " ")
            for t in shared[:3]
        )
        if not self.model:
            value = 0.60 * lexical
        else:
            value = 0.90 * semantic + (0.22 if source_id is None else 0.07) * lexical
            if source.identifiers and target.identifiers and not same_id:
                value *= 0.75
        # A document cited by the current note is more specific than every
        # document that cites the same broad project overview.
        value += 0.65 * same_id + 0.36 * subject + (1.5 if outgoing else 0.24 * incoming)
        # A question about a confirmation code should favor a record adding
        # an identifier over boilerplate repeating only the project name.
        # These are ranking cues, never assertions that an approval exists.
        if same_id and source.terms.keys() & _EVIDENCE and target.identifiers - source.identifiers:
            value += 0.32
        if key in self.kinds and value >= 0.18 and source.terms.keys() & _INTENTS[self.kinds[key]]:
            value += 0.17
        return _Signal(value, tuple(shared[:4]), outgoing or incoming, semantic >= 0.195, passage)

    def _neighbors_of(self, key):
        if key in self._neighbors:
            return self._neighbors[key]
        doc = self.docs[key]
        weights = Counter()
        for ref in sorted(self.edges.get(key, ())):
            weights[ref] += 2.0
        # Spread through uncommon phrases and reference codes only. Do not
        # connect a whole library via its most frequent project name.
        for term in doc.terms:
            peers = self.postings[term]
            if len(peers) < 2 or len(peers) > min(48, max(3, len(self.docs) // 4)):
                continue
            w = self._weight(doc, term) / (len(peers) - 1)
            for other in peers:
                if other != key:
                    weights[other] += w
        links = weights.most_common(_MAX_NEIGHBORS)
        total = sum(v for _, v in links)
        self._neighbors[key] = tuple((k, w / total) for k, w in links)
        return self._neighbors[key]

    def _walk(self, seeds):
        # Personalized PageRank with restart, truncated to three iterations.
        # Only the best mass carriers fan out. The graph is built on demand.
        total = sum(seeds.values())
        if not total:
            return {}
        restart = {key: v / total for key, v in seeds.items()}
        mass = restart
        for _ in range(3):
            new = Counter({k: 0.4 * v for k, v in restart.items()})
            for key, v in nlargest(32, mass.items(), key=lambda x: x[1]):
                for target, p in self._neighbors_of(key):
                    new[target] += 0.6 * v * p
            mass = new
        return mass

    def _contrast(self, path):
        """Recover the subject of a path through a shared hub.

        For example, two contracts can reference the same policy. Words
        specific to the contract we came from help distinguish its follow-up
        evidence from the other contract. A co-reference alone is weak.
        """
        if len(path) < 2:
            return None, ()
        parent, current = path[-2:]
        first = self.docs[parent]
        if current in first.references:
            peers = sorted(
                k for k in self.edges.get(current, ()) if k not in path and current in self.docs[k].references
            )
        else:
            # Parallel projects often have similarly worded status records
            # without formal note references. Require significant overlap and
            # do not confuse changed values on a shared ticket with another topic.
            peers = []
            for other, _ in self._neighbors_of(parent):
                if other in path:
                    continue
                candidate = self.docs[other]
                shared = first.terms.keys() & candidate.terms.keys()
                if len(shared) < 3 or first.identifiers & candidate.identifiers:
                    continue
                ratio = len(shared) / max(len(first.terms), len(candidate.terms))
                if ratio >= 0.68 and (not self.model or similarity(first.vector, candidate.vector) > 0.52):
                    peers.append(other)
        if not peers:
            return None, ()
        distinguishing = first.terms.keys() - self.docs[current].terms.keys()
        for key in peers:
            distinguishing.difference_update(self.docs[key].terms)
            if not distinguishing:
                return None, ()
        keywords = sorted(distinguishing, key=lambda t: (-self._weight(first, t), t))[:12]
        cue = " ".join(first.labels[t] for t in keywords)
        return _features(cue, self.model), set(peers)

    def topics(self, candidates=None, *, limit=6):
        """Pick useful ways to disambiguate a set, without asking the user.

        For a candidate term, approximate the information gained by choosing
        that topic with the entropy of its two-way split of relevance mass.
        Avoid spending multiple links on nearly identical subsets.
        """
        weights = (
            {row.key: max(0.05, row.score) for row in candidates}
            if candidates is not None
            else dict.fromkeys(self.docs, 1.0)
        )
        total = sum(weights.values())
        if len(weights) < 3:
            return []
        groups = {}
        for key in weights:
            for term in self.docs[key].terms:
                if len(term) >= 3 and not term.isdigit():
                    groups.setdefault(term, set()).add(key)
        possible = []
        for term, group in groups.items():
            if not 2 <= len(group) < len(weights):
                continue
            p = math.fsum(weights[k] for k in group) / total
            if not 0 < p < 1:
                continue
            entropy = -p * math.log2(p) - (1 - p) * math.log2(1 - p)
            sample = self.docs[min(group)]
            label = sample.labels[term]
            if len(label.encode()) > 100 or not label.isprintable():
                continue
            scale = 1.6 if term in sample.identifiers else 1.15 if term in sample.names else 1.0
            possible.append((entropy * scale, term, label, group))
        chosen = []
        for _, _, label, group in nlargest(80, possible):
            if all(len(group & previous) / len(group | previous) < 0.7 for _, previous in chosen):
                chosen.append((label, group))
            if len(chosen) >= limit:
                break
        return [(label, len(group)) for label, group in chosen]

    def complete(self, text, path=(), *, limit=5, max_bytes=128):
        """One-click searches from the selection, biased by the current branch.

        Complete a literal prefix only. Unlike a spelling correction this can
        never change the submitted query. Selecting a suggestion starts an
        independent, editable search across all granted records.
        """
        fragment = _PREFIX.search(text)
        if not fragment:
            return []
        prior = text[: fragment.start()]
        prefix = _fold(fragment[0])
        if self._vocabulary is None:
            self._vocabulary = sorted(self.postings)
        words = self._vocabulary
        focus = tuple(k for k in reversed(path[-4:]) if k in self.docs)
        context = {_fold(t) for t in _WORD.findall(prior)} - _STOP

        def weighted():
            for i in range(bisect_left(words, prefix), len(words)):
                term = words[i]
                if not term.startswith(prefix):
                    break
                if term == prefix or len(term) < 3:
                    continue
                refs = self.postings[term]
                doc = self.docs[refs[0]]
                label = doc.labels[term]
                if not label.isprintable() or len((prior + label).encode()) > max_bytes:
                    continue
                affinity = max(
                    (0.66**j for j, k in enumerate(focus) if term in self.docs[k].terms), default=0.0
                )
                shared = any(self.docs[k].terms.keys() & context for k in refs) if context else False
                weight = (
                    4 * affinity
                    + 3 * shared
                    + 1.5 * (term in doc.identifiers)
                    + 0.8 * (term in doc.names or label[0].isupper())
                    + math.log1p(min(8, len(refs)))
                )
                yield weight, prior + label, len(refs)

        return [(label, count) for _, label, count in nlargest(limit, weighted(), key=lambda row: row[0])]

    def exact(self, query):
        phrase = _fold(_clean(query))
        if not phrase:
            return []
        return [
            Match(key, 1.0, "exact text", _excerpt(doc.text, (), phrase))
            for key, doc in self.docs.items()
            if _literal_match(doc.normalized, phrase)
        ]

    def search(self, query, *, limit=25):
        """Bridge a natural-language question to evidence through its top match.

        Keep the first three direct answers intact. Two positions can surface
        corroborating sources we would otherwise need a separate GET to find.
        No implied click is recorded, and codes or literal matches stay direct.
        """
        direct = self.recommend(query=query, limit=limit)
        if (
            not self.model
            or not direct
            or limit <= 3
            or direct[0].score < 0.25
            or direct[0].reason in ("note reference", "exact text")
            or len(query.split()) < 2
            or any(c.isdigit() for c in query)
        ):
            return direct
        anchor = direct[0]
        top = direct[:3]
        related = self.recommend(
            path=(anchor.key,),
            query=query,
            covered=tuple(row.key for row in top[1:]),
            limit=2,
        )
        keys = {row.key for row in top}
        seen = {self.docs[k].normalized for k in keys}
        for row in related:
            if row.score < 0.25 or self.docs[row.key].normalized in seen:
                continue
            top.append(
                Match(
                    row.key,
                    min(row.score, anchor.score),
                    f"related to top match · note.{anchor.key}",
                    row.snippet,
                )
            )
            seen.add(self.docs[row.key].normalized)
        top.extend(row for row in direct if self.docs[row.key].normalized not in seen)
        return top[:limit]

    def recommend(
        self, *, path=(), query="", limit=5, diversify=True, graph=True, covered=(), visible=None, group=()
    ):
        """Path is oldest to newest. A group is simultaneous, with no last item.

        Visible limits excerpt generation to the current page. Scoring and
        diversity still include every candidate needed for stable pagination.
        """
        path = tuple(k for k in path if k in self.docs)
        group = sorted((set(group) & self.docs.keys()) - set(path))
        query = _clean(query)
        if (not path and not query and not group) or limit <= 0:
            return []
        if not path and not group and re.fullmatch(r"[+−-]?[0-9]+(?:[.,][0-9]+)*", query):
            return self.exact(query)[:limit]
        question = _features(query, self.model) if query else None
        prior = question
        seeds = []
        for i, key in enumerate(path[-4:]):
            prior = self._anchor(key, prior)
            seeds.append((key, prior, 0.66 ** (min(len(path), 4) - i - 1)))
        seeds.reverse()
        if group:
            weight = 1 / math.sqrt(len(group))
            seeds.extend((key, self._anchor(key, prior), weight) for key in group)
        contrast, peers = self._contrast(path)
        if query:
            seeds.append((None, question, 0.72 if path else 1.0))
        seen = set(path) | set(group) | (set(covered) & self.docs.keys())
        # Exact duplicates of an already visited record do not advance the task.
        copies = {self.docs[key].normalized for key in seen}
        scores = {}
        matches = {}
        folded = _fold(query)
        for key, doc in self.docs.items():
            if key in seen or doc.normalized in copies:
                continue
            signals = []
            for prior, source, weight in seeds:
                signal = self._signal(key, source, source_id=prior)
                value = signal.value
                literal = bool(prior is None and _literal_match(doc.normalized, folded))
                if literal:
                    value += 0.86
                signals.append((weight * value, signal, prior, literal))
            value, signal, prior, literal = max(signals, key=lambda a: a[0])
            total = value + 0.55 * (sum(s[0] for s in signals) - value)
            strongest = any(s.direct or s.terms or s.related or exact for _, s, _, exact in signals)
            if contrast:
                cue = self._signal(key, contrast)
                total += 0.8 * cue.value + (0.26 if cue.terms else 0)
                if key in peers:
                    total *= 0.25
                if cue.terms or (cue.related and not strongest):
                    signal, prior = cue, path[-2]
                    strongest = True
            if not strongest:
                continue
            scores[key] = total
            matches[key] = (signal, prior, literal)
        # A first, isolated note has no disambiguating trail yet. Avoid
        # amplifying incidental shared terms until we have a second signal.
        if graph and (len(path) > 1 or any(self.edges.get(k) for k in path) or (query and path)):
            origins = {k: w for k, _, w in seeds if k}
            if query:
                for key in nlargest(4, scores, key=scores.get):
                    if scores[key] > 0.26:
                        origins[key] = 0.32 * scores[key]
            for key, mass in self._walk(origins).items():
                if key in seen:
                    continue
                if key in scores:
                    scores[key] += min(0.08, 0.35 * mass)
                elif mass > 0.055 and self.docs[key].normalized not in copies:
                    scores[key] = min(0.30, 0.12 + mass)
                    matches[key] = (_Signal(0, (), False, False), None, False)
        pool = nlargest(max(limit * 3, 40), scores, key=scores.get)
        ranked = []
        penalty = Counter()
        while pool and len(ranked) < limit:
            key = max(pool, key=lambda k: scores[k] - penalty[k])
            pool.remove(key)
            signal, prior, literal = matches[key]
            doc = self.docs[key]
            if scores[key] < 0.16 and not (literal or signal.direct):
                continue
            if signal.direct:
                reason = "note reference"
            elif literal:
                reason = "exact text"
            elif signal.terms:
                reason = "in common · " + ", ".join(doc.labels[t] for t in signal.terms[:2])
            elif signal.related:
                reason = "similar meaning"
            else:
                reason = "linked topic"
            if prior and (not path or prior != path[-1]):
                reason += " via note." + prior
            snippet = ""
            if visible is None or len(ranked) in visible:
                snippet = _passage(
                    doc.text, seeds, signal.terms, query if literal else "", self.model, focus=signal.passage
                )
            ranked.append(Match(key, scores[key], reason, snippet))
            if diversify:
                for candidate in pool.copy():
                    overlap = _overlap(
                        self._subjects.get(key, doc), self._subjects.get(candidate, self.docs[candidate])
                    )
                    if overlap == 1:
                        pool.remove(candidate)
                    else:
                        penalty[candidate] = max(penalty[candidate], 0.34 * max(0, overlap - 0.20))
        return ranked
