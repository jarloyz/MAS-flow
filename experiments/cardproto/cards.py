#!/usr/bin/env python3
"""Throwaway prototype of MAS-Flow card storage + index (docs/classifier.md §11).

migrate <board.md> <outdir>   split board.md into <outdir>/cards/<ID>.md, verify no text lost
index <outdir>                build <outdir>/index.sqlite from the card files
candidates <outdir> <ID|"free text"> [limit]   related cards as JSON
stats <outdir>                sizes
"""
import json, re, sqlite3, sys, time
from pathlib import Path

CARD = re.compile(r"^- \[([^\]]+)\]\s*(.*)$")
ID = re.compile(r"\b([A-Z][A-Z0-9]*(?:-[A-Za-z0-9]+)+)\b")
FILE = re.compile(r"`([^`\s]*(?:/|\.(?:gd|tres|tscn|sh|json|gdshader|py|php|ts|tsx|js|md|godot))[^`\s]*)`")
KV = re.compile(r"^([a-záéíóúñ_]+):\s*(.*)$", re.I)
REL = re.compile(r"^(after|from|related|absorbe|bloquea)\b[: ]\s*(.*)$", re.I)
STATE = {"in progress": "in_progress", "blocked": "blocked", "ready": "ready", "inbox": "inbox", "done": "done", "entrada": "entrada"}
STOP = set("para como cuando desde sobre entre todos todas tiene the and with from that this sin con por los las del una uno que más".split())


def parse(board: Path):
    cards, section = [], None
    for line in board.read_text().split("\n"):
        if line.startswith("## "):
            section = STATE.get(line[3:].strip().lower())
            continue
        m = CARD.match(line)
        if m and section:
            cards.append({"id": m.group(1), "estado": section, "raw": [line]})
        elif cards and section and line.startswith(("  ", "\t")) and line.strip():
            cards[-1]["raw"].append(line)
    for c in cards:
        text = CARD.match(c["raw"][0]).group(2)
        segs = [s.strip() for s in text.split(" · ")]
        c["title"], fields, notes, edges = segs[0], {}, [], []
        for s in segs[1:]:
            kv, rel = KV.match(s), REL.match(s)
            if rel:
                kind = rel.group(1).lower()
                for t in ID.findall(rel.group(2)):
                    edges.append((kind, t))
                notes.append(s) if kind in ("from", "related") and not ID.findall(rel.group(2)) else None
            elif kv and len(kv.group(1)) <= 14:
                fields.setdefault(kv.group(1).lower(), kv.group(2))
            else:
                notes.append(s)
        full = "\n".join(c["raw"])
        c["fields"], c["notes"], c["edges"] = fields, notes, sorted(set(edges))
        classes = [re.sub(r"(?<!^)(?=[A-Z])", "_", k).lower() for k in re.findall(r"`([A-Z][a-z]+(?:[A-Z][a-z0-9]+)+)`", full)]
        c["files"] = sorted(set(FILE.findall(full)) | {f"class:{k}" for k in classes})
        c["text"] = full
    return cards


def write_card(c, out: Path):
    f = c["fields"]
    fm = [f"id: {c['id']}", f"estado: {c['estado']}", f"title: {json.dumps(c['title'], ensure_ascii=False)}"]
    for k in sorted(f):
        fm.append(f"{k}: {json.dumps(f[k], ensure_ascii=False)}")
    for kind in sorted({k for k, _ in c["edges"]}):
        fm.append(f"{kind}: [{', '.join(t for k, t in c['edges'] if k == kind)}]")
    if c["files"]:
        fm.append(f"files: {json.dumps(c['files'], ensure_ascii=False)}")
    body = "\n".join(["---", *fm, "---", "", "## Texto original", "", c["text"], ""])
    name = re.sub(r"[^A-Za-z0-9_.+-]", "_", c["id"])
    (out / f"{name}.md").write_text(body)


def migrate(board, outdir):
    out = Path(outdir) / "cards"
    out.mkdir(parents=True, exist_ok=True)
    cards = parse(Path(board))
    for c in cards:
        write_card(c, out)
    # fidelity: every card line of the board appears verbatim in some card file
    blob = "\n".join(p.read_text() for p in out.glob("*.md"))
    lost = [l for c in cards for l in c["raw"] if l not in blob]
    print(json.dumps({"cards": len(cards), "files": len(list(out.glob('*.md'))), "lines_lost": len(lost),
                      "by_estado": {s: sum(c["estado"] == s for c in cards) for s in set(c["estado"] for c in cards)}}))


def fm_parse(p: Path):
    txt = p.read_text()
    head = txt.split("---", 2)[1]
    d = {}
    for line in head.strip().split("\n"):
        k, _, v = line.partition(": ")
        if v.startswith("[") and not v.startswith('["'):
            d[k] = [x.strip() for x in v[1:-1].split(",") if x.strip()]
        else:
            try:
                d[k] = json.loads(v)
            except json.JSONDecodeError:
                d[k] = v
    d["_text"] = txt.split("## Texto original", 1)[1]
    return d


def index(outdir):
    t0 = time.time()
    db = Path(outdir) / "index.sqlite"
    db.unlink(missing_ok=True)
    con = sqlite3.connect(db)
    con.executescript("""
      CREATE TABLE cards(id TEXT PRIMARY KEY, estado TEXT, title TEXT, cap TEXT, track TEXT, fase TEXT, grupo TEXT);
      CREATE TABLE files(card TEXT, path TEXT);
      CREATE TABLE edges(src TEXT, kind TEXT, dst TEXT);
      CREATE VIRTUAL TABLE fts USING fts5(id UNINDEXED, title, body);
    """)
    for p in (Path(outdir) / "cards").glob("*.md"):
        d = fm_parse(p)
        con.execute("INSERT INTO cards VALUES(?,?,?,?,?,?,?)", (d["id"], d["estado"], d["title"], d.get("cap"), d.get("track"), d.get("fase"), d.get("grupo")))
        con.executemany("INSERT INTO files VALUES(?,?)", [(d["id"], f) for f in d.get("files", [])])
        for kind in ("after", "from", "related", "absorbe", "bloquea"):
            con.executemany("INSERT INTO edges VALUES(?,?,?)", [(d["id"], kind, t) for t in d.get(kind, [])])
        con.execute("INSERT INTO fts VALUES(?,?,?)", (d["id"], d["title"], d["_text"]))
    con.commit()
    print(json.dumps({"index_kb": round(db.stat().st_size / 1024), "seconds": round(time.time() - t0, 2)}))


def norm(path):  # compare footprints by file name without extension (tests ↔ code)
    stem = Path(path.rstrip("/*").removeprefix("class:")).name.split(".")[0]
    return stem.replace("_test", "").replace("_", "").lower()


def candidates(outdir, key, limit=10):
    t0 = time.time()
    con = sqlite3.connect(Path(outdir) / "index.sqlite")
    open_ = "estado NOT IN ('done')"
    row = con.execute("SELECT id, title, cap FROM cards WHERE id=?", (key,)).fetchone()
    if row:
        cid, title, cap = row
        files = [r[0] for r in con.execute("SELECT path FROM files WHERE card=?", (cid,))]
        body = con.execute("SELECT body FROM fts WHERE id=?", (cid,)).fetchone()[0]
    else:
        cid, title, cap, body = None, key, None, key
        files = FILE.findall(key) or re.findall(r"\b[\w/]+\.(?:gd|tres|sh|json)\b", key)
    score, why = {}, {}

    def add(card, pts, reason):
        if card == cid:
            return
        score[card] = score.get(card, 0) + pts
        why.setdefault(card, []).append(reason)

    if cap:
        for (c,) in con.execute(f"SELECT id FROM cards WHERE cap=? AND {open_}", (cap,)):
            add(c, 2, "misma cap")
    stems = {norm(f) for f in files}
    for c, p in con.execute(f"SELECT f.card, f.path FROM files f JOIN cards k ON k.id=f.card WHERE {open_}"):
        if norm(p) in stems:
            add(c, 3, f"archivo {Path(p).name}")
    if cid:
        for src, kind, dst in con.execute("SELECT src, kind, dst FROM edges WHERE src=? OR dst=?", (cid, cid)):
            other = dst if src == cid else src
            if con.execute(f"SELECT 1 FROM cards WHERE id=? AND {open_}", (other,)).fetchone():
                add(other, 3, f"grafo {kind}")
    words = [w for w in re.findall(r"[A-Za-záéíóúñ_]{5,}", title + " " + body[:400]) if w.lower() not in STOP][:25]
    if words:
        q = " OR ".join(f'"{w}"' for w in dict.fromkeys(words))
        for c, rank in con.execute(f"SELECT fts.id, bm25(fts) FROM fts JOIN cards k ON k.id=fts.id WHERE fts MATCH ? AND {open_} ORDER BY bm25(fts) LIMIT 15", (q,)):
            add(c, round(min(3, -rank / 4), 1), "texto")
    top = sorted(score.items(), key=lambda kv: -kv[1])[: int(limit)]
    titles = dict(con.execute("SELECT id, title FROM cards"))
    print(json.dumps({"for": cid or key[:60], "ms": round((time.time() - t0) * 1000),
                      "candidates": [{"id": c, "score": round(s, 1), "why": sorted(set(why[c])), "title": titles[c][:70]} for c, s in top]},
                     ensure_ascii=False, indent=1))


def stats(outdir):
    con = sqlite3.connect(Path(outdir) / "index.sqlite")
    print(json.dumps({
        "open_cards": con.execute("SELECT count(*) FROM cards WHERE estado!='done'").fetchone()[0],
        "with_cap": con.execute("SELECT count(*) FROM cards WHERE cap IS NOT NULL AND estado!='done'").fetchone()[0],
        "with_files": con.execute("SELECT count(DISTINCT card) FROM files").fetchone()[0],
        "edges": con.execute("SELECT count(*) FROM edges").fetchone()[0],
        "caps": con.execute("SELECT count(DISTINCT cap) FROM cards WHERE estado!='done'").fetchone()[0],
        "biggest_cap": con.execute("SELECT cap, count(*) n FROM cards WHERE estado!='done' GROUP BY cap ORDER BY n DESC LIMIT 3").fetchall(),
    }, ensure_ascii=False))


if __name__ == "__main__":
    cmd, *a = sys.argv[1:]
    {"migrate": migrate, "index": index, "candidates": candidates, "stats": stats}[cmd](*a)
