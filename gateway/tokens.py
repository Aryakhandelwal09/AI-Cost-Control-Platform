"""Offline token counting. tiktoken if its encoding is available, else words x 1.3.

tiktoken downloads its encoding file on first use; if that fails (offline, firewall)
we silently fall back to the heuristic so the gateway never breaks.
"""
_encoder = None
_tried = False


def _get_encoder():
    global _encoder, _tried
    if not _tried:
        _tried = True
        try:
            import tiktoken
            _encoder = tiktoken.get_encoding("o200k_base")
        except Exception:
            _encoder = None
    return _encoder


def count_tokens(text: str) -> int:
    if not text:
        return 0
    enc = _get_encoder()
    if enc is not None:
        return len(enc.encode(text))
    return max(1, round(len(text.split()) * 1.3))


def count_messages_tokens(messages: list[dict]) -> int:
    # +3 per message approximates role/format overhead
    return sum(count_tokens(m.get("content", "")) + 3 for m in messages)
