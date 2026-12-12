# cardproto — throwaway prototype of card storage + index

Not part of MAS-Flow. Validates `docs/classifier.md` §11 (results there). Standard library only (Python 3, sqlite3 with FTS5).

```
python3 cards.py migrate <board.md> <outdir>    # one file per card in <outdir>/cards/, reports lines lost
python3 cards.py index <outdir>                 # <outdir>/index.sqlite: cards, files, edges, fts
python3 cards.py candidates <outdir> <ID|"free text"> [limit]
python3 cards.py stats <outdir>
```

Run it on a copy or point `<outdir>` outside the repo: it never writes the board. Known limits: board parsing is heuristic (`· key: value` segments, `after`/`from`/`related` followed by IDs), footprints come only from backticked paths and class names in the card text, and scoring weights are guesses.
