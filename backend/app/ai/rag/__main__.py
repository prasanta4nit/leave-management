"""Rebuild or query the policy index.

    python -m app.ai.rag --reindex
    python -m app.ai.rag "can I carry forward casual leave" --country IN
"""

import argparse

from .retriever import get_retriever


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("query", nargs="?")
    p.add_argument("--country", default=None)
    p.add_argument("--reindex", action="store_true")
    args = p.parse_args()
    r = get_retriever()
    if args.reindex:
        print(r.reindex(force=True))
    if args.query:
        for h in r.search(args.query, args.country):
            print(f"{h.score:.3f}  (vec {h.vector:.2f} / kw {h.keyword:.2f})  {h.chunk.doc_title} §{h.chunk.section} {h.chunk.heading}")


if __name__ == "__main__":
    main()
