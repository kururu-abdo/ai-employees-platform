"""Bounded lexical retrieval over an employee's own reference documents."""
import re
import unicodedata


_STOP = set("a an and are can do does for how i in is of on the to what when where with "
            "عن من على في هل متى كيف ما هي هو كم عندكم ممكن اريد".split())


def _tokens(text):
    text = "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(c))
    return {w for w in re.findall(r"\w+", text)
            if len(w) > 1 and w not in _STOP}


def _chunks(body):
    for line in body.splitlines():
        line = line.strip()
        while line:
            if len(line) <= 700:
                yield line
                break
            end = line.rfind(" ", 400, 700)
            if end < 0:
                end = 700
            yield line[:end]
            line = line[end:].lstrip()


def retrieve(documents, question):
    """Rank excerpts by distinct query words and return at most three."""
    query = _tokens(question)
    if not query:
        return []
    hits = []
    for doc in documents:
        title_matches = query & _tokens(doc["title"])
        for chunk in _chunks(doc["body"]):
            matches = query & _tokens(chunk)
            score = len(matches | title_matches) + 0.5 * len(matches)
            if score:
                hits.append((score, {"id": "kb-" + doc["id"], "title": doc["title"],
                                     "excerpt": chunk}))
    hits.sort(key=lambda item: item[0], reverse=True)
    return [hit for _, hit in hits[:3]]
