"""Finding secrets and private addresses in text before a plugin sends or stores it elsewhere."""


def find(text: str, *, diff: bool = False) -> list[str]:
    """Why `text` may leak something, one reason per finding; `[]` when nothing is found.

    It looks for the shapes of keys and tokens and for IPv4 addresses, for the value of every
    secret (the environment and `secrets.env`, by a name like `TOKEN` or `API_KEY`), for every
    URL and URL password set for a plugin, and for every host a plugin setting names (as a whole
    word, in any case, in its punycode form too). A reason names where a value came from, never
    the value. With `diff`, `text` is a unified diff and only its added lines count.
    """
    # Imported here: the values come from core's config, and this module imports no core.
    from speakrail import leaks

    return leaks.find(text, diff=diff)
