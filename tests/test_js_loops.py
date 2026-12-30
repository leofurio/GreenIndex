"""Chiamate di rete (GC020) e query (GC021) nei cicli JavaScript/TypeScript."""

import pytest

from greenindex.analyzer import Analyzer


def _found(src, name="a.ts"):
    result = Analyzer(use_repo_config=False).analyze_source(name, src)
    return [(v.rule_id, v.line) for v in result.violations if v.rule_id in ("GC020", "GC021")]


@pytest.mark.parametrize("rule_id, line, src", [
    ("GC020", 2, "for (const id of ids) {\n  await fetch(`/u/${id}`, { signal });\n}\n"),
    ("GC020", 1, "for (const id of ids) await axios.get(url + id);\n"),
    ("GC020", 1, "await Promise.all(ids.map((id) => fetch(id)));\n"),
    ("GC020", 1, "await Promise.all(ids.map(async (id: string): Promise<R> => { return window.fetch(id); }));\n"),
    ("GC020", 2, "ids.forEach(function (id) {\n  $.getJSON(id);\n});\n"),
    ("GC020", 1, "do { r = await axios<T>(url); } while (r.next);\n"),
    ("GC020", 1, "while (await fetch(url)) { }\n"),
    ("GC020", 1, "const load = async () => { for (const x of xs) { await fetch(x); } };\n"),
    ("GC021", 1, "for (const u of us) { await prisma.post.findMany({ where: { u } }); }\n"),
    ("GC021", 1, "for (const u of us) { await prisma.$queryRaw`SELECT 1`; }\n"),
    ("GC021", 1, "for (const u of us) { await pool.query('SELECT a FROM b WHERE c = 1'); }\n"),
    ("GC021", 1, "us.map(u => User.findById(u.id));\n"),
    ("GC021", 1, "for (const u of us) { await strapi.db.query(uid).findOne({ id }); }\n"),
])
def test_flagged_once(rule_id, line, src):
    assert _found(src) == [(rule_id, line)]


@pytest.mark.parametrize("src", [
    "await fetch(url);\nfor (const x of xs) { f(x); }\nawait fetch(url);\n",
    # L'iterabile è valutato una volta sola.
    "for (const x of await fetch(url)) { f(x); }\n",
    "(await axios.get(url)).data.map((x) => x.id);\n",
    # Funzioni definite nel ciclo ma eseguite altrove.
    "for (const b of bs) { b.onclick = () => fetch(b.url); }\n",
    "for (const b of bs) { b.addEventListener('click', () => { fetch(b.url); }); }\n",
    "xs.map((x) => <a onClick={() => fetch(x.url)}>{x.n}</a>);\n",
    "for (const x of xs) { function g() { return fetch(x); } }\n",
    "xs.map((x) => ({ id: x, load: async (y) => { await fetch(x); } }));\n",
    # Nuovi tentativi, batch, omonimi, testo.
    "for (let attempt = 0; attempt < 3; attempt++) { await fetch(url); }\n",
    "for (const x of xs) { bulk.find({ x }).upsert().updateOne({ y }); }\n",
    "for (const x of xs) { cache.fetch(x); map.get(x); }\n",
    "for (const x of xs) { log('fetch(x)'); } // fetch(x)\n",
    "Symbol.for(x); fetch(url);\n",
    # Sorgente incompleto: nessuna eccezione.
    "for (const x of xs) { fetch(x\n",
])
def test_not_flagged(src):
    assert _found(src, "a.tsx") == []


def test_plain_javascript_and_suppression():
    src = "for (const x of xs) {\n  fetch(x); // greenindex: ignore GC020\n  fetch(x);\n}\n"
    assert _found(src, "a.js") == [("GC020", 3)]
