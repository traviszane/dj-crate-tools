"""Self-contained HTML for reports: no external scripts or fonts, works offline from a file."""

from __future__ import annotations

import html

CSS = """
:root{--bg:#fff;--fg:#1c1c1e;--muted:#6b6b70;--line:#e3e3e8;--card:#f6f6f8;--accent:#2f5fd0}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--fg:#ececf0;--muted:#9a9aa2;--line:#2c2c31;--card:#1d1d21;--accent:#7ea2ff}}
body{background:var(--bg);color:var(--fg);font:14px/1.45 -apple-system,system-ui,sans-serif;margin:0;padding:24px 16px;max-width:1400px;margin:auto}
h1{font-size:22px;margin:0 0 4px} h2{font-size:17px;margin:28px 0 8px} p{color:var(--muted);margin:6px 0 14px}
.stats{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0 20px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;min-width:120px}
.stat b{display:block;font-size:22px}.stat span{color:var(--muted);font-size:12px}
.wrap{overflow-x:auto;border:1px solid var(--line);border-radius:10px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{text-align:left;padding:6px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{position:sticky;top:0;background:var(--card);cursor:pointer;user-select:none;white-space:nowrap}
th:after{content:" \\2195";color:var(--muted);font-size:11px}
tr:hover td{background:var(--card)}
td.path{font-family:ui-monospace,Menlo,monospace;font-size:11px;color:var(--muted);word-break:break-all}
a{color:var(--accent)} button{background:var(--accent);color:#fff;border:0;border-radius:6px;padding:4px 10px;cursor:pointer}
.links a{margin-right:8px;white-space:nowrap} .tag{color:var(--muted)}
input.filter{padding:6px 10px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);margin:6px 0;width:min(360px,100%)}
"""

JS = """
document.querySelectorAll('table.sortable').forEach(t=>{t.querySelectorAll('th').forEach((th,i)=>{th.onclick=()=>{
const rows=[...t.tBodies[0].rows];const dir=th.dataset.dir==='asc'?'desc':'asc';th.dataset.dir=dir;
rows.sort((a,b)=>{const x=a.cells[i].dataset.v??a.cells[i].innerText,y=b.cells[i].dataset.v??b.cells[i].innerText;
const nx=parseFloat(x),ny=parseFloat(y);const c=(!isNaN(nx)&&!isNaN(ny))?nx-ny:x.localeCompare(y);return dir==='asc'?c:-c});
rows.forEach(r=>t.tBodies[0].appendChild(r))}})});
document.querySelectorAll('input.filter').forEach(inp=>{inp.oninput=()=>{const q=inp.value.toLowerCase();
document.getElementById(inp.dataset.table).querySelectorAll('tbody tr').forEach(r=>{r.style.display=r.innerText.toLowerCase().includes(q)?'':'none'})}});
"""

_counter = [0]


def esc(value) -> str:
    return html.escape("" if value is None else str(value))


def table(headers: list[str], rows: list[list], sort_col: int | None = None, raw_cols: set[int] | None = None,
          path_cols: set[int] | None = None) -> str:
    """A sortable, filterable table. Cells are escaped unless their column is in raw_cols."""
    _counter[0] += 1
    tid = f"t{_counter[0]}"
    raw_cols = raw_cols or set()
    path_cols = path_cols if path_cols is not None else {i for i, h in enumerate(headers) if "path" in h.lower()}
    head = "".join(f"<th>{esc(h)}</th>" for h in headers)
    body = []
    for row in rows:
        cells = []
        for i, v in enumerate(row):
            cls = ' class="path"' if i in path_cols else ""
            cells.append(f"<td{cls}>{v if i in raw_cols else esc(v)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return (
        f'<input class="filter" data-table="{tid}" placeholder="Filter rows...">'
        f'<div class="wrap"><table id="{tid}" class="sortable"><thead><tr>{head}</tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table></div>"
    )


def html_page(title: str, body: str, extra_js: str = "") -> str:
    return (
        f"<!doctype html><html lang=en><head><meta charset=utf-8>"
        f'<meta name=viewport content="width=device-width,initial-scale=1"><title>{esc(title)}</title>'
        f"<style>{CSS}</style></head><body><h1>{esc(title)}</h1>{body}<script>{JS}{extra_js}</script></body></html>"
    )
