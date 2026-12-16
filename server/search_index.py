"""Indexed legacy search with an opt-in Boolean query grammar."""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from datetime import date, datetime, time, timezone
from threading import Lock

try:
    from server.library_state import initialize as initialize_library_state
    from server.search import close_spelling, normalize, query_concepts, spelling_limit
except ModuleNotFoundError:
    from library_state import initialize as initialize_library_state
    from search import close_spelling, normalize, query_concepts, spelling_limit


SCHEMA = """
CREATE TABLE IF NOT EXISTS gallery_normalized_titles (
    gallery_id INTEGER PRIMARY KEY REFERENCES galleries(id) ON DELETE CASCADE,
    english TEXT NOT NULL, japanese TEXT NOT NULL, pretty TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gallery_page_counts (
    gallery_id INTEGER PRIMARY KEY REFERENCES galleries(id) ON DELETE CASCADE,
    page_count INTEGER NOT NULL, archive_mtime_ns INTEGER NOT NULL, archive_size INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS saved_searches (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
    query TEXT NOT NULL, sort TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vocabulary_revision (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL);
INSERT OR IGNORE INTO vocabulary_revision VALUES (1, 0);
CREATE INDEX IF NOT EXISTS search_terms_length ON gallery_search_terms(length(term),term);
CREATE VIRTUAL TABLE IF NOT EXISTS gallery_search_fts USING fts5(
    document, tokenize='trigram case_sensitive 1'
);
CREATE TRIGGER IF NOT EXISTS search_doc_insert AFTER INSERT ON gallery_search BEGIN
    INSERT OR REPLACE INTO gallery_search_fts(rowid,document) VALUES (NEW.gallery_id,NEW.document);
    DELETE FROM gallery_normalized_titles WHERE gallery_id=NEW.gallery_id;
    UPDATE vocabulary_revision SET revision=revision+1 WHERE id=1;
END;
CREATE TRIGGER IF NOT EXISTS search_doc_update AFTER UPDATE OF document ON gallery_search BEGIN
    INSERT OR REPLACE INTO gallery_search_fts(rowid,document) VALUES (NEW.gallery_id,NEW.document);
    DELETE FROM gallery_normalized_titles WHERE gallery_id=OLD.gallery_id;
    UPDATE vocabulary_revision SET revision=revision+1 WHERE id=1;
END;
CREATE TRIGGER IF NOT EXISTS search_doc_delete AFTER DELETE ON gallery_search BEGIN
    DELETE FROM gallery_search_fts WHERE rowid=OLD.gallery_id;
    DELETE FROM gallery_normalized_titles WHERE gallery_id=OLD.gallery_id;
    UPDATE vocabulary_revision SET revision=revision+1 WHERE id=1;
END;
CREATE TRIGGER IF NOT EXISTS search_titles_stale AFTER UPDATE OF title_english,title_japanese,title_pretty ON galleries
WHEN OLD.title_english!=NEW.title_english OR OLD.title_japanese!=NEW.title_japanese OR OLD.title_pretty!=NEW.title_pretty
BEGIN
    DELETE FROM gallery_normalized_titles WHERE gallery_id=OLD.id;
END;
INSERT OR IGNORE INTO gallery_normalized_titles
SELECT id,nh_normalize(title_english),nh_normalize(title_japanese),nh_normalize(title_pretty) FROM galleries;
INSERT INTO gallery_search_fts(rowid,document) SELECT gallery_id,document FROM gallery_search;
"""
LEXEME = re.compile(
    r'\s*(?:([()])|(?:([a-zA-Z]+)(>=|<=|[=:<>]))?(?:"([^"]+)"|([^\s()"]+)))'
)
MATCH_VOCABULARY = "s.gallery_id IN (SELECT gallery_id FROM gallery_search_terms WHERE term IN (SELECT value FROM json_each(?)))"


def initialize(db):
    initialize_library_state(db)
    if db.execute("PRAGMA user_version").fetchone()[0] < 3:
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version=3; COMMIT;")


def escaped(term):
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def literal_filter(literals):
    """Use FTS candidates only for literal phrases the trigram tokenizer can represent."""
    literals = sorted(literals)
    patterns = ["%" + escaped(term) + "%" for term in literals]
    checks = " OR ".join("s.document LIKE ? ESCAPE '\\'" for _ in literals)
    # The same normalized text is indexed and matched by the exact LIKE predicate.
    # Keep punctuation and control-character inputs on the legacy LIKE path.
    if all(len(term) >= 3 and all(char.isalnum() or char == " " for char in term) for term in literals):
        match = " OR ".join('"' + term + '"' for term in literals)
        return f"s.gallery_id IN (SELECT rowid FROM gallery_search_fts WHERE gallery_search_fts MATCH ?) AND ({checks})", [match, *patterns]
    return f"({checks})", patterns


def parse_advanced(query):
    """Parse explicit AND, OR and NOT, with implicit AND and parentheses."""
    if len(query) > 300:
        raise ValueError("advanced query is too long")
    tokens = []
    index = 0
    query = query.strip()
    while index < len(query):
        match = LEXEME.match(query, index)
        if match is None:
            raise ValueError("invalid advanced query near " + query[index:index + 16])
        paren, name, compare, phrase, word = match.groups()
        if paren:
            tokens.append((paren,))
        elif name:
            tokens.append(("filter", name.lower(), compare, phrase or word))
        elif word in ("AND", "OR", "NOT"):
            tokens.append((word,))
        else:
            tokens.append(("word", phrase or word, phrase is not None))
        if len(tokens) > 64:
            raise ValueError("advanced query contains too many terms")
        index = match.end()

    position = 0

    def peek():
        return tokens[position][0] if position < len(tokens) else None

    def atom():
        nonlocal position
        kind = peek()
        if kind == "NOT":
            position += 1
            return "NOT", atom()
        if kind == "(":
            position += 1
            node = expression()
            if peek() != ")":
                raise ValueError("expected closing parenthesis")
            position += 1
            return node
        if kind not in ("word", "filter"):
            raise ValueError("expected a search term")
        node = tokens[position]
        position += 1
        return node

    def conjunction():
        nonlocal position
        node = atom()
        while peek() in ("AND", "word", "filter", "(", "NOT"):
            if peek() == "AND":
                position += 1
            node = "AND", node, atom()
        return node

    def expression():
        nonlocal position
        node = conjunction()
        while peek() == "OR":
            position += 1
            node = "OR", node, conjunction()
        return node

    if not tokens:
        return ("all",)
    result = expression()
    if position != len(tokens):
        raise ValueError("unexpected token in advanced query")
    return result


def compile_filter(name, compare, value):
    operator = "=" if compare == ":" else compare
    if name == "pages":
        if not re.fullmatch(r"[0-9]{1,5}", value):
            raise ValueError("pages requires a number, for example pages>=20")
        return ("g.id IN (SELECT gallery_id FROM gallery_page_counts AS p WHERE "
                f"p.page_count{operator}? AND p.archive_mtime_ns=g.archive_mtime_ns AND p.archive_size=g.archive_size)", [int(value)])
    if name == "downloaded":
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("downloaded requires YYYY-MM-DD")
        try:
            stamp = datetime.combine(date.fromisoformat(value), time(), tzinfo=timezone.utc).timestamp()
        except ValueError as exc:
            raise ValueError("downloaded requires YYYY-MM-DD") from exc
        if operator == "=":
            return "g.downloaded_at>=? AND g.downloaded_at<?", [stamp, stamp + 86400]
        if operator == ">":
            return "g.downloaded_at>=?", [stamp + 86400]
        if operator == "<=":
            return "g.downloaded_at<?", [stamp + 86400]
        return f"g.downloaded_at{operator}?", [stamp]
    if operator != "=":
        raise ValueError(f"{name} requires ':' or '='")
    if name == "language":
        slug = re.sub(r"[^\w]+", "-", normalize(value)).strip("-")
        if not slug:
            raise ValueError("language requires a language slug")
        return ("""g.id IN (SELECT gt.gallery_id FROM gallery_taxonomies gt JOIN taxonomies t
                         ON t.id=gt.taxonomy_id AND t.type=gt.taxonomy_type
                         WHERE t.type='language' AND t.slug=?)""", [slug])
    if name == "reading":
        states = {"completed": "completed=1", "in-progress": "completed=0", "unread": "1"}
        if value not in states:
            raise ValueError("reading accepts unread, in-progress, or completed")
        negation = "NOT " if value == "unread" else ""
        return f"g.id {negation}IN (SELECT gallery_id FROM reading_progress WHERE page_count>0 AND {states[value]})", []
    if name == "collection":
        if value.isascii() and value.isdecimal() and len(value) <= 18:
            return "g.id IN (SELECT gallery_id FROM collection_items WHERE collection_id=?)", [int(value)]
        return """g.id IN (SELECT i.gallery_id FROM collection_items i JOIN collections c
                          ON c.id=i.collection_id WHERE c.name_key=?)""", [value.casefold()]
    raise ValueError(f"unknown search filter {name}")


class SearchIndex:
    def __init__(self, aliases) -> None:
        self.aliases = aliases
        self.cache = OrderedDict()
        self.lock = Lock()

    def _closest(self, db, term, limit):
        revision = db.execute("SELECT revision FROM vocabulary_revision WHERE id=1").fetchone()[0]
        key = revision, term
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
        # A transposition can disturb two adjacent segments. With 2d+1 disjoint
        # segments, a vocabulary word within distance d contains at least one.
        segments = tuple(dict.fromkeys(term[i * len(term) // (2*limit+1):(i+1) * len(term) // (2*limit+1)]
                                       for i in range(2*limit+1)))
        any_segment = " OR ".join("instr(term,?)>0" for _ in segments)
        candidates = db.execute(f"""SELECT DISTINCT term FROM gallery_search_terms
                                 WHERE length(term) BETWEEN ? AND ? AND ({any_segment})""",
                                (len(term) - limit, len(term) + limit, *segments))
        distance = limit
        closest = set()
        for (word,) in candidates:
            if not close_spelling(term, word, distance):
                continue
            if distance == 2 and close_spelling(term, word, 1):
                closest.clear()
                distance = 1
            closest.add(word)
        with self.lock:
            self.cache[key] = closest
            self.cache.move_to_end(key)
            while len(self.cache) > 128:
                self.cache.popitem(last=False)
        return closest

    def concept(self, db, literals, fuzzy):
        condition, args = literal_filter(literals)
        scores = []
        score_args = []
        for term in sorted(literals):
            pattern = "%" + escaped(term) + "%"
            scores.append("""CASE WHEN coalesce(n.english,nh_normalize(g.title_english))=?
                    OR coalesce(n.japanese,nh_normalize(g.title_japanese))=?
                    OR coalesce(n.pretty,nh_normalize(g.title_pretty))=? THEN 100
                 WHEN coalesce(n.english,nh_normalize(g.title_english)) LIKE ? ESCAPE '\\'
                    OR coalesce(n.japanese,nh_normalize(g.title_japanese)) LIKE ? ESCAPE '\\'
                    OR coalesce(n.pretty,nh_normalize(g.title_pretty)) LIKE ? ESCAPE '\\' THEN 60
                 WHEN s.document LIKE ? ESCAPE '\\' THEN 30 ELSE 0 END""")
            score_args.extend((term, term, term, pattern, pattern, pattern, pattern))
        if fuzzy and not db.execute(f"SELECT 1 FROM gallery_search s WHERE {condition} LIMIT 1", args).fetchone():
            matches = set()
            for term in fuzzy:
                if limit := spelling_limit(term):
                    matches.update(self._closest(db, term, limit))
            if matches:
                values = json.dumps(sorted(matches), ensure_ascii=False)
                return MATCH_VOCABULARY, [values], f"CASE WHEN {MATCH_VOCABULARY} THEN 10 ELSE 0 END", [values]
        return condition, args, scores[0] if len(scores) == 1 else "max(" + ",".join(scores) + ")", score_args

    def _advanced(self, db, node):
        kind, *values = node
        if kind == "all":
            return "1", [], "0", []
        if kind == "filter":
            clause, args = compile_filter(*values)
            return clause, args, "0", []
        if kind == "word":
            value, quote = values
            concepts = query_concepts(f'"{value}"' if quote else value, self.aliases)
            return self._concepts(db, concepts)
        left = self._advanced(db, values[0])
        if kind == "NOT":
            return f"NOT ({left[0]})", left[1], "0", []
        right = self._advanced(db, values[1])
        return self._join((left, right), kind)

    @staticmethod
    def _join(queries, operator):
        conditions, args, scores, score_args = zip(*queries)
        return (f" {operator} ".join(f"({sql})" for sql in conditions), [arg for group in args for arg in group],
                "+".join(f"({score})" for score in scores), [arg for group in score_args for arg in group])

    def _concepts(self, db, concepts):
        queries = [self.concept(db, exact, fuzzy) for exact, fuzzy in concepts if exact]
        return self._join(queries, "AND") if queries else ("0", [], "0", [])

    def query(self, db, query, advanced=False):
        if advanced:
            return self._advanced(db, parse_advanced(query))
        return self._concepts(db, query_concepts(query, self.aliases))
