"""Split long Markdown into chunks on line boundaries."""


def split_text(text, max_chars):
    """Return a list of chunks no longer than max_chars. Hard-cut any single long line."""
    if len(text) <= max_chars:
        return [text]
    chunks, cur, size = [], [], 0
    for line in text.split("\n"):
        pieces = [line[i:i + max_chars] for i in range(0, len(line), max_chars)] or [""]
        for piece in pieces:
            if cur and size + len(piece) + 1 > max_chars:
                chunks.append("\n".join(cur))
                cur, size = [], 0
            cur.append(piece)
            size += len(piece) + 1
    if cur:
        chunks.append("\n".join(cur))
    return chunks
