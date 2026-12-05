"""Exportiert das Dashboard als eine statische HTML-Seite (interaktive Plotly-Charts, ohne Server).

    python scripts/export_html.py [ausgabe.html]

Nutzt dieselben Module und Einstellungen wie die App (config.yaml, MMT-Werte aus reference/).
Datenbasis: nur Sessions mit MMT-Werten.
"""
from __future__ import annotations

import html
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ivb import data as D  # noqa: E402
from ivb.backtest import BTParams, metrics, run  # noqa: E402
from ivb.charts import LEVEL_STYLE, add_fan, session_chart  # noqa: E402
from ivb.config import LevelParams, ScenarioParams, SessionParams, data_dir, load_config  # noqa: E402
from ivb.levels import compute_levels  # noqa: E402
from ivb.patterns import PatternParams, edge_score, level_vs_random, pattern_events, with_controls  # noqa: E402
from ivb.scenarios import (SCENARIOS, build_matrices, conditional, fan, session_events, status_at,  # noqa: E402
                           status_text, touch_probability)
from ivb.sessions import build_sessions, session_bounds  # noqa: E402
from ivb.stats import analogs, fade_at_ext, level_reactions, wilson  # noqa: E402
from ivb.validation import apply_mmt, compare, load_reference  # noqa: E402

WT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
DTZ = "Europe/Berlin"


def esc(x) -> str:
    return html.escape(str(x))


def day(d) -> str:
    d = pd.Timestamp(d)
    return f"{WT[d.weekday()]} {d:%d.%m.%Y}"


def table(df: pd.DataFrame, fmts: dict | None = None, cls: str = "") -> str:
    fmts = fmts or {}
    head = "".join(f"<th>{esc(c)}</th>" for c in df.columns)
    rows = []
    for _, r in df.iterrows():
        cells = []
        for c in df.columns:
            v = r[c]
            if v is None or (isinstance(v, float) and not np.isfinite(v)):
                s, num = "–", False
            elif c in fmts:
                s, num = fmts[c].format(v), True
            elif isinstance(v, (int, float, np.integer, np.floating)):
                s, num = f"{v:,.1f}" if isinstance(v, (float, np.floating)) else f"{v}", True
            else:
                s, num = str(v), False
            cells.append(f"<td class='{'n' if num else ''}'>{esc(s)}</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return f"<div class='scroll'><table class='{cls}'><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"


FIGS: dict[str, dict] = {}


def fig_div(fid: str, fig: go.Figure, h: int | None = None) -> str:
    fig.update_layout(autosize=True, width=None)
    if h:
        fig.update_layout(height=h)
    FIGS[fid] = json.loads(fig.to_json())
    return f"<div class='plot' id='{fid}' style='height:{fig.layout.height or 420}px'></div>"


def dark(fig: go.Figure, h: int, title: str = "") -> go.Figure:
    fig.update_layout(template="plotly_dark", paper_bgcolor="#0E1117", plot_bgcolor="#0E1117", height=h,
                      margin=dict(l=10, r=20, t=40, b=10), title=title)
    return fig


def main(out: Path) -> None:
    cfg = load_config()
    sp, lp, sc = SessionParams.from_cfg(cfg), LevelParams.from_cfg(cfg), ScenarioParams.from_cfg(cfg)
    _, _, length = session_bounds(sp)
    df = D.load_history(data_dir(cfg))
    lv0 = compute_levels(build_sessions(df, sp), lp)
    ref = load_reference()
    lv = apply_mmt(lv0, ref)
    mx = build_matrices(df, sp, lv.index)
    ev = session_events(mx, lv, sc, sp.ivb_minutes)
    basis = lv.index[lv["level_src"].str.startswith("MMT") & lv["complete"]]
    E = ev.loc[basis]
    n_b = len(basis)
    rng = f"{basis.min():%d.%m.%Y} – {basis.max():%d.%m.%Y}"

    def clock(d, m):
        return f"{(lv.at[d, 'open_utc'] + pd.Timedelta(minutes=int(m))).tz_convert(DTZ):%H:%M}"

    def ci(k, n):
        lo, hi = wilson(k, n)
        return f"{lo * 100:.0f}–{hi * 100:.0f} %" if n else "–"

    sec = {}

    # ------------------------------------------------------------------ Heute
    d = basis[-1]
    row = lv.loc[d]
    M = 120
    e = ev.loc[d]
    idx, me = analogs(lv, ev, d, M, use_quintile=False, use_pd=False, use_status=True, pool=basis)
    sub = ev.loc[idx]
    cond = conditional(sub, M)
    n = cond["n"]
    price = float(mx.close[mx.index.get_loc(d), M - 1])
    w = float(row["ivb_width"])
    extra, cards = {}, []
    for col in ["std3_up", "std2_up", "std1_up", "ext_avg_up", "prot_up", "ivb_high", "ivb_mid", "ivb_low",
                "prot_dn", "ext_avg_dn", "std1_dn", "std2_dn", "std3_dn", "pd_ivb_high", "pd_ivb_mid", "pd_ivb_low"]:
        v = row.get(col)
        if v is None or pd.isna(v):
            continue
        lab, color, *_ = LEVEL_STYLE[col]
        t = e.get(f"t_{col}", -1)
        if col in ("ivb_high", "ivb_low"):
            right = ""
        elif t is not None and 0 <= t < M:
            right = f"<span class='ok'>✓ {clock(d, t)}</span>"
            extra[col] = "  ✓"
        else:
            p, med, _ = touch_probability(sub, col, M)
            right = (f"<b>{p * 100:.0f} %</b><small>{ci(round(p * n), n)}"
                     f"{' · Median ' + str(int(med)) + ' min' if np.isfinite(med) else ''}</small>") if n else ""
            if n:
                extra[col] = f"  · {p * 100:.0f} %"
        cards.append(f"<div class='lvl' style='border-color:{color}'><div><span style='color:{color}'>{esc(lab)}</span>"
                     f"<br>{v:,.1f} <small>{(v - price) / price * 100:+.2f} %</small></div><div class='r'>{right}</div></div>")
    fig = session_chart(df, row, DTZ, length, tf=5, upto_m=M, ghost_rest=True, label_extra=extra, height=640,
                        title=f"BTCUSDT 5m · Stand {clock(d, M)} · danach blass: was tatsächlich passierte")
    fz = fan(mx, lv, idx, M) if n >= 5 else None
    if fz is not None:
        add_fan(fig, fz, row["open_utc"], DTZ, price, w, tf=5)
    hi_, lo_ = row["ivb_high"], row["ivb_low"]
    where = (f"{(price - hi_) / w:.2f} Breiten über dem IVB-High" if price > hi_ else
             f"{(lo_ - price) / w:.2f} Breiten unter dem IVB-Low" if price < lo_ else "in der IVB")
    sc_rows = pd.DataFrame({"Szenario": list(SCENARIOS.values()),
                            "Anteil": [cond.get("scenarios", {}).get(k, 0) * 100 for k in SCENARIOS],
                            "Fälle": [int((sub["scenario"] == k).sum()) for k in SCENARIOS]})
    sec["heute"] = f"""
<h2>{day(d)} · Stand {clock(d, M)}</h2>
<p class='lead'>Preis {price:,.0f} liegt <b>{where}</b>. Status: {esc(status_text(me))}.</p>
<div class='kpis'>
 <div><small>IVB-Breite</small><b>{w:,.0f} $</b><small>{row['ivb_width_pct']:.2f} % vom Preis</small></div>
 <div><small>Breiten-Perzentil</small><b>{row['width_pctile']:.0f}</b><small>Quintil {int(row['width_quintile'])}</small></div>
 <div><small>Lage zur Vortags-IVB</small><b>{esc(row['pd_position'])}</b></div>
 <div><small>Levels</small><b>{esc(row['level_src'])}</b></div>
 <div><small>Vergleichsfälle</small><b>{n}</b><small class='warn'>{'unter 30 Fällen' if n < 30 else ''}</small></div>
</div>
<div class='two'><div><h3>Levels · Berührung bis Session-Ende</h3><small>aus {n} MMT-Sessions mit gleichem Status · ✓ = schon erreicht</small>{''.join(cards)}</div>
<div>{fig_div('f_heute', fig)}</div></div>
<h3>Was passierte in vergleichbaren Sessions? ({n} Fälle)</h3>
{table(sc_rows, {'Anteil': '{:.0f} %', 'Fälle': '{:.0f}'})}
<p class='note'>Vergleichsfälle: MMT-Sessions vor diesem Tag mit demselben Status um {clock(d, M)}. In der App ist die Uhrzeit frei wählbar.</p>"""

    # ------------------------------------------------------------------ Statistik
    cnt = E["scenario"].value_counts().reindex(list(SCENARIOS)).fillna(0).astype(int)
    f = go.Figure(go.Bar(x=cnt.values / n_b * 100, y=list(SCENARIOS.values()), orientation="h", marker_color="#5C6BC0",
                         text=[f"{v / n_b * 100:.0f} %  ({ci(v, n_b)}, n={v})" for v in cnt.values],
                         textposition="outside"))
    dark(f, 330, "Szenario-Häufigkeit").update_layout(xaxis=dict(range=[0, 80], ticksuffix=" %"),
                                                      yaxis=dict(autorange="reversed"), margin=dict(l=10, r=10, t=40, b=10))
    lr = level_reactions(E)
    lvr = level_vs_random(mx, lv, basis)
    sec["statistik"] = f"""
<h2>Statistik · {n_b} Sessions mit MMT-Werten ({rng})</h2>
<p class='warn'>Unter 30 Fällen: Quoten mit großer Unsicherheit – siehe 95-%-Bereiche.</p>
{fig_div('f_scen', f)}
<h3>Verhalten bei Berührung</h3>
{table(lr, {'Berührt n': '{:.0f}', 'Berührt %': '{:.1f}', 'Weiter zum nächsten %': '{:.1f}', 'Zurück in IVB %': '{:.1f}', 'Median Minute': '{:.0f}'})}
<p class='note'>„Weiter“ und „Zurück in IVB“ beziehen sich auf Sessions, die das Level berührt haben.</p>
<h3>Halten die Levels besser als Zufall?</h3>
{table(lvr, {'Berührungen': '{:.0f}', 'hält %': '{:.1f}', 'Zufall hält %': '{:.1f}', 'Vorteil pp': '{:+.1f}', 'z': '{:+.1f}'})}
<p class='note'>Gehalten = Preis dreht 0,25 IVB-Breiten zurück, bevor er 0,25 Breiten durch das Level läuft. Zufall = dieselbe Messung an Level ± 0,25 / 0,5 Breiten. Erst ab |z| ≥ 2 kein Zufall.</p>
<h3>Fade-Quote an EXT AVG</h3>
{table(fade_at_ext(E), {'EXT AVG berührt': '{:.0f}', 'Fade zurück in IVB %': '{:.1f}', 'weiter bis STD-1 %': '{:.1f}'})}"""

    # ------------------------------------------------------------------ Muster
    rows = []
    sub_mx = mx.rows(basis)
    L = lv.loc[basis]
    W = L["ivb_width"].to_numpy(float)
    for col, mode in [("ivb_high", "res"), ("ivb_low", "sup"), ("prot_up", "res"), ("prot_dn", "sup"),
                      ("ext_avg_up", "res"), ("ext_avg_dn", "sup"), ("pd_ivb_high", "res"), ("pd_ivb_low", "sup")]:
        for tf in (0, 5, 15):
            r, c = with_controls(sub_mx, L[col].to_numpy(float), W, PatternParams(mode=mode, tol_pct=0.05, confirm_tf=tf))
            k = int((r["out1"] == "Ziel").sum())
            dd, z = edge_score(r, c)
            rows.append({"Level": LEVEL_STYLE[col][0], "Drehung": "Short" if mode == "res" else "Long",
                         "Bestätigung": "keine" if tf == 0 else f"{tf}m-Close", "Fälle": len(r),
                         "1R vor SL %": k / len(r) * 100 if len(r) else np.nan, "95 %-Bereich": ci(k, len(r)),
                         "Zufall %": (c["out1"] == "Ziel").mean() * 100 if len(c) else np.nan,
                         "Ø R brutto": r["R1_brutto"].mean() if len(r) else np.nan,
                         "Ø R nach Kosten": r["R1"].mean() if len(r) else np.nan})
    sec["muster"] = f"""
<h2>Muster an Levels · {n_b} MMT-Sessions</h2>
<p class='lead'>Preis läuft an ein Level (Toleranz 0,05 %), optional bestätigt eine Kerze die Drehung, Entry zum Close, SL hinter dem Extrem + 0,05 Breiten. Gemessen: 1R vor SL – am Level und an Zufallslevels (± 0,25 / 0,5 Breiten).</p>
{table(pd.DataFrame(rows), {'Fälle': '{:.0f}', '1R vor SL %': '{:.0f}', 'Zufall %': '{:.0f}', 'Ø R brutto': '{:+.2f}', 'Ø R nach Kosten': '{:+.2f}'})}
<p class='note'>Kosten 0,05 % hin+zurück. Bei so wenigen Fällen ist kein Unterschied zum Zufall nachweisbar. In der App: Level, Toleranz, Bestätigung, Wartezeit und SL-Puffer frei einstellbar, Fälle mit Chart.</p>"""

    # ------------------------------------------------------------------ Backtest
    p = BTParams(min_rr=float(cfg["backtest"]["min_rr"]), min_rr_enabled=bool(cfg["backtest"]["min_rr_enabled"]),
                 fee_pct=float(cfg["backtest"]["fee_pct"]), slippage_pct=float(cfg["backtest"]["slippage_pct"]))
    blocks = []
    for label, pp in [("mit Mindest-CRV 2R", p), ("ohne Mindest-CRV", BTParams(**{**p.__dict__, "min_rr_enabled": False}))]:
        tr = run(mx, lv, ev, pp, sp.ivb_minutes, days=basis)
        mrow = []
        for rule in ["Alle", "B", "C", "D"]:
            t = tr if rule == "Alle" or tr.empty else tr[tr["rule"] == rule]
            mt = metrics(t if len(t) else None)
            mrow.append({"Regel": rule, **mt, "Ø R brutto": t["R_brutto"].mean() if len(t) else np.nan})
        mdf = pd.DataFrame(mrow)
        blocks.append(f"<h3>{label}</h3>" + table(mdf, {"Trades": "{:.0f}", "Trefferquote %": "{:.0f}", "Ø R": "{:+.2f}",
                                                       "Summe R": "{:+.1f}", "Profit-Faktor": "{:.2f}",
                                                       "Max. Drawdown R": "{:.1f}", "Längste Verlustserie": "{:.0f}",
                                                       "Ø R brutto": "{:+.2f}"}))
        if len(tr) and label.startswith("ohne"):
            tv = pd.DataFrame({"Datum": [day(x) for x in tr["session"]], "Regel": tr["rule"], "Richtung": tr["side"],
                               "Entry-Zeit": [clock(x, m) for x, m in zip(tr["session"], tr["entry_m"])],
                               "Entry": tr["entry"], "SL": tr["sl"], "TP": tr["tp"], "Exit": tr["exit"],
                               "Ausstieg": tr["exit_reason"], "R": tr["R"], "R brutto": tr["R_brutto"]})
            f = go.Figure()
            for rule in ["B", "C", "D"]:
                t = tr[tr["rule"] == rule]
                if len(t):
                    f.add_trace(go.Scatter(x=list(range(1, len(t) + 1)), y=t["R"].cumsum(), name=f"Regel {rule}", mode="lines+markers"))
            dark(f, 300, "Equity in R (ohne Mindest-CRV, je Trade)")
            blocks.append(fig_div("f_eq", f) + table(tv, {"Entry": "{:,.1f}", "SL": "{:,.1f}", "TP": "{:,.1f}",
                                                         "Exit": "{:,.1f}", "R": "{:+.2f}", "R brutto": "{:+.2f}"}))
    sec["backtest"] = f"""
<h2>Backtest · Regeln B, C, D · {n_b} MMT-Sessions</h2>
<p class='lead'>B: nach Akzeptanz Limit am PROT-Retest, SL IVB-Rand, TP EXT AVG · C: nach PROT-Stich ohne Akzeptanz Entry beim 15m-Close zurück in der IVB, SL hinter dem Extrem, TP IVB-Mitte · D: Fade an EXT AVG, SL STD-1, TP PROT. 1m-Ausführung, SL und TP in derselben Minute = SL, Kosten {2 * (p.fee_pct + p.slippage_pct):.3f} % hin+zurück.</p>
{''.join(blocks)}"""

    # ------------------------------------------------------------------ Sessions
    srows = pd.DataFrame({"Datum": [day(x) for x in basis], "Szenario": E["scenario"].map(SCENARIOS).values,
                          "Levels": lv.loc[basis, "level_src"].values, "IVB High": lv.loc[basis, "ivb_high"].values,
                          "IVB Low": lv.loc[basis, "ivb_low"].values, "Breite": lv.loc[basis, "ivb_width"].values,
                          "PROT UP": lv.loc[basis, "prot_up"].values, "PROT DN": lv.loc[basis, "prot_dn"].values,
                          "EXT AVG UP": lv.loc[basis, "ext_avg_up"].values, "EXT AVG DN": lv.loc[basis, "ext_avg_dn"].values,
                          "PD-Lage": lv.loc[basis, "pd_position"].values})[::-1]
    opts, charts = [], []
    for i, x in enumerate(basis[::-1]):
        fid = f"f_s{i}"
        opts.append(f"<option value='{fid}'>{day(x)} · {esc(SCENARIOS[ev.at[x, 'scenario']])}</option>")
        charts.append(fig_div(fid, session_chart(df, lv.loc[x], DTZ, length, tf=5, height=600,
                                                  title=f"{day(x)} · Levels: {lv.at[x, 'level_src']}")))
    sec["sessions"] = f"""
<h2>Sessions mit MMT-Werten ({n_b})</h2>
{table(srows, {c: '{:,.1f}' for c in ['IVB High', 'IVB Low', 'Breite', 'PROT UP', 'PROT DN', 'EXT AVG UP', 'EXT AVG DN']})}
<h3>Chart</h3><select id='sel'>{''.join(opts)}</select>
<div id='scharts'>{''.join(f"<div class='sc' data-id='{f'f_s{i}'}'>{c}</div>" for i, c in enumerate(charts))}</div>"""

    # ------------------------------------------------------------------ Validierung
    cmp_ = compare(lv0, ref).dropna(subset=["Berechnet"])
    cmp_["Gruppe"] = np.where(cmp_["key"].str.startswith(("ivb", "pd")), "IVB / PD IVB",
                              np.where(cmp_["key"].str.startswith("prot"), "PROT", "EXT / STD"))
    agg = cmp_.groupby("Gruppe").apply(lambda g: pd.Series({"Werte": len(g), "Ø |Diff| $": g["Diff $"].abs().mean(),
                                                            "Ø |Diff| %": (g["Diff $"].abs() / g["MMT"] * 100).mean(),
                                                            "exakt (< 0,1 $)": (g["Diff $"].abs() < 0.1).mean() * 100}),
                                       include_groups=False).reset_index()
    sec["validierung"] = f"""
<h2>Validierung · eigene Berechnung gegen MMT</h2>
{table(agg, {'Werte': '{:.0f}', 'Ø |Diff| $': '{:,.1f}', 'Ø |Diff| %': '{:.2f}', 'exakt (< 0,1 $)': '{:.0f} %'})}
<p class='note'>IVB und Vortags-IVB stimmen exakt. PROT und EXT/STD rechnet MMT mit einer eigenen Kalibrierung; die App nutzt deshalb an diesen Tagen die eingetragenen MMT-Werte.</p>"""

    tabs = [("heute", "Heute"), ("statistik", "Statistik"), ("muster", "Muster"), ("backtest", "Backtest"),
            ("sessions", "Sessions"), ("validierung", "Validierung")]
    nav = "".join(f"<a href='#{k}' data-t='{k}'>{v}</a>" for k, v in tabs)
    body = "".join(f"<section id='s-{k}' class='tab'>{sec[k]}</section>" for k, _ in tabs)
    page = TEMPLATE.replace("__NAV__", nav).replace("__BODY__", body).replace(
        "__FIGS__", json.dumps(FIGS, separators=(",", ":")).replace("</", "<\\/")).replace(
        "__STAND__", f"Stand {pd.Timestamp.now(tz=DTZ):%d.%m.%Y %H:%M} · Daten bis {df['ts'].iloc[-1]:%d.%m.%Y}")
    from plotly.offline import get_plotlyjs
    page = page.replace("__PLOTLYJS__", get_plotlyjs().replace("\ufffd", "\\ufffd"))
    out.write_text(page, encoding="utf-8")
    print(f"geschrieben: {out} ({out.stat().st_size / 1e6:.1f} MB)")


TEMPLATE = """<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>IVB-Dashboard BTC</title>
<style>
/* VOICE: nüchterner Trading-Desk, wie die App
   IDEA: Bildschirm des Dashboards, als Snapshot zum Mitnehmen
   PICTURE: Session-Chart mit Levels und Prognose-Fächer
   COLOUR and TYPE: dunkles Terminal #0E1117, IVB-Gold, PROT-Pink; Inter
   LAYOUT: Reiter oben, je Reiter eine Seite der App */
:root{color-scheme:dark;--bg:#0E1117;--card:#151922;--ink:#E6E6E6;--mut:#8A93A2;--line:#262A33;--acc:#F2B705}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 Inter,system-ui,sans-serif;overflow-x:clip}
header{position:sticky;top:0;z-index:5;background:#0B0E13;border-bottom:1px solid var(--line);padding:10px max(3vw,12px)}
header h1{font-size:18px;margin:0 0 6px}header small{color:var(--mut)}
nav{display:flex;gap:6px;overflow-x:auto}nav a{flex:none;color:var(--ink);text-decoration:none;padding:8px 14px;border-radius:8px;border:1px solid var(--line);min-height:40px}
nav a.on{background:var(--acc);color:#111;border-color:var(--acc);font-weight:600}
main{padding:16px max(3vw,12px) 60px;max-width:1500px;margin:auto}
h2{font-size:26px;line-height:1.15;margin:8px 0 10px}h3{font-size:18px;margin:26px 0 8px}
.lead{font-size:17px;color:#C9CED6}.note{color:var(--mut);font-size:13px}.warn{color:#FFB74D}.ok{color:#81C784}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:12px 0}
.kpis div{background:var(--card);border-radius:8px;padding:10px 12px;display:flex;flex-direction:column}
.kpis b{font-size:20px}.kpis small{color:var(--mut)}
.two{display:grid;grid-template-columns:minmax(0,320px) minmax(0,1fr);gap:16px}
@media(max-width:900px){.two{grid-template-columns:minmax(0,1fr)}}
.lvl{display:flex;justify-content:space-between;align-items:center;gap:8px;background:var(--card);border-left:3px solid;border-radius:4px;padding:5px 10px;margin:4px 0}
.lvl small{color:var(--mut);font-size:12px;display:block}.lvl .r{text-align:right}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13.5px;margin:6px 0}
th,td{border-bottom:1px solid var(--line);padding:6px 9px;text-align:left;white-space:nowrap}th{color:var(--mut);font-weight:500}
td.n{text-align:right;font-variant-numeric:tabular-nums}
.plot{width:100%}.tab{display:none}.tab.on{display:block}
select{background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:10px;font-size:16px;max-width:100%}
.sc{display:none}.sc.on{display:block}
</style></head><body>
<header><h1>IVB-Dashboard · BTCUSDT-Perps</h1><small>__STAND__ · Snapshot der App, nur Sessions mit MMT-Werten</small><nav>__NAV__</nav></header>
<main>__BODY__</main>
<script>__PLOTLYJS__</script>
<script>{
const FIGS=__FIGS__;const drawn=new Set();
function draw(id){const el=document.getElementById(id);if(!el||drawn.has(id)||!window.Plotly)return;const f=FIGS[id];
 Plotly.newPlot(el,f.data,Object.assign({},f.layout,{autosize:true}),{responsive:true,displaylogo:false,scrollZoom:true});drawn.add(id)}
function show(t){const ok=['heute','statistik','muster','backtest','sessions','validierung'];if(!ok.includes(t))t='heute';
 document.querySelectorAll('.tab').forEach(s=>s.classList.toggle('on',s.id==='s-'+t));
 document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('on',a.dataset.t===t));
 document.querySelectorAll('#s-'+t+' .plot').forEach(p=>{if(!p.closest('.sc')||p.closest('.sc.on'))draw(p.id)});
 document.querySelectorAll('#s-'+t+' .plot').forEach(p=>{if(drawn.has(p.id))Plotly.Plots.resize(p)})}
const sel=document.getElementById('sel');
function pick(){document.querySelectorAll('.sc').forEach(s=>s.classList.toggle('on',s.dataset.id===sel.value));draw(sel.value)}
if(sel){sel.addEventListener('change',pick);pick()}
addEventListener('hashchange',()=>show(location.hash.slice(1)));show(location.hash.slice(1));
}</script></body></html>"""

if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "ivb_dashboard_export.html")
