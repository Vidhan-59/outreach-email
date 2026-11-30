"""Matches a company's own web pages to Sheetal's products (by name, alias or CAS number) and to cluster keywords."""
import re


def _pattern(term):
    term = re.escape(term.strip().lower()).replace(r"\ ", r"[\s\-]+")
    return re.compile(rf"(?<![a-z0-9]){term}(?![a-z0-9])", re.I)


def product_index(names, prod_rows, aliases):
    """[(product name, [compiled patterns])] for the given Products-tab names."""
    index = []
    for name in names:
        row = prod_rows.get(name, {})
        terms = {name}
        if row.get("Category") == "Ayurvedic Products" and name.lower().endswith(" powder"):
            terms.add(name[: -len(" powder")])           # "Amla Powder" also matches "amla"
        cas = str(row.get("CAS number") or "").strip()
        if re.fullmatch(r"\d{2,7}-\d{2}-\d", cas):
            terms.add(cas)
        terms |= {alias for alias, target in aliases.items() if target == name}
        index.append((name, [_pattern(t) for t in terms if len(t.strip()) >= 3]))
    return index


def match_products(text, index):
    """Products mentioned in the text, most mentions first."""
    hits = []
    for name, patterns in index:
        n = sum(len(p.findall(text)) for p in patterns)
        if n:
            hits.append((n, name))
    return [name for _, name in sorted(hits, key=lambda x: -x[0])]


def keyword_hits(text, keywords):
    return sorted({k for k in keywords if _pattern(k).search(text)})
