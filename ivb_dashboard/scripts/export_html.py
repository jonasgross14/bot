"""Exportiert das Dashboard als eine statische, interaktive HTML-Seite (ohne Server, ohne Plotly).

    python scripts/export_html.py [ausgabe.html]

Der Chart-Reiter rechnet im Browser: Tag und Uhrzeit wählen → Status, Vergleichs-Sessions,
Wahrscheinlichkeiten je Level und Prognose-Fächer werden sofort neu bestimmt (nur Ereignisse
vor der gewählten Uhrzeit, nur Vergleichs-Sessions vor dem gewählten Tag).

Nutzt dieselben Module und Einstellungen wie die App (config.yaml, MMT-Werte aus reference/).
"""
from __future__ import annotations

import html
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ivb import data as D  # noqa: E402
from ivb.backtest import BTParams, metrics, run  # noqa: E402
from ivb.charts import LEVEL_STYLE  # noqa: E402
from ivb.config import LevelParams, ScenarioParams, SessionParams, data_dir, load_config  # noqa: E402
from ivb.levels import compute_levels  # noqa: E402
from ivb.patterns import PatternParams, level_vs_random, with_controls  # noqa: E402
from ivb.scenarios import SCENARIOS, TOUCH_LEVELS, build_matrices, session_events  # noqa: E402
from ivb.sessions import build_sessions  # noqa: E402
from ivb.stats import fade_at_ext, level_reactions, wilson  # noqa: E402
from ivb.validation import apply_mmt, compare, load_reference  # noqa: E402

WT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
LKEYS = ["std3_up", "std2_up", "std1_up", "ext_avg_up", "prot_up", "ivb_high", "ivb_mid", "ivb_low",
         "prot_dn", "ext_avg_dn", "std1_dn", "std2_dn", "std3_dn", "pd_ivb_high", "pd_ivb_mid", "pd_ivb_low"]
TCOLS = [*TOUCH_LEVELS, "acc_up", "acc_dn"]


def esc(x) -> str:
    return html.escape(str(x))


def day(d) -> str:
    d = pd.Timestamp(d)
    return f"{WT[d.weekday()]} {d:%d.%m.%Y}"


def table(df: pd.DataFrame, fmts: dict | None = None, rowattr=None) -> str:
    fmts = fmts or {}
    head = "".join(f"<th>{esc(c)}</th>" for c in df.columns)
    rows = []
    for i, (_, r) in enumerate(df.iterrows()):
        cells = []
        for c in df.columns:
            v = r[c]
            if v is None or (isinstance(v, float) and not np.isfinite(v)):
                s, num = "–", False
            elif c in fmts:
                s, num = fmts[c].format(v).replace(",", " "), True
            elif isinstance(v, (int, float, np.integer, np.floating)):
                s, num = (f"{v:.1f}" if isinstance(v, (float, np.floating)) else f"{v}"), True
            else:
                s, num = str(v), False
            cells.append(f"<td class='{'n' if num else ''}'>{esc(s)}</td>")
        attr = rowattr(i) if rowattr else ""
        rows.append(f"<tr {attr}>" + "".join(cells) + "</tr>")
    return f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"


def hbars(items: list[tuple[str, float, str]], color: str = "#5C6BC0") -> str:
    """Einfache horizontale Balken: (Label, Anteil 0..1, rechter Text)."""
    out = []
    for lab, v, txt in items:
        out.append(f"<div class='hb'><span>{esc(lab)}</span><div><i style='width:{max(v, 0) * 100:.1f}%;"
                   f"background:{color}'></i></div><em>{esc(txt)}</em></div>")
    return "<div class='hbars'>" + "".join(out) + "</div>"


def equity_svg(series: dict[str, list[float]]) -> str:
    colors = {"B": "#42A5F5", "C": "#FFB74D", "D": "#BA68C8"}
    allv = [0.0] + [x for s in series.values() for x in np.cumsum(s)]
    lo, hi = min(allv), max(allv)
    n = max((len(s) for s in series.values()), default=1)
    W, H, P = 600, 180, 8
    sy = (H - 2 * P) / ((hi - lo) or 1)
    sx = (W - 2 * P) / max(n, 1)
    y0 = H - P - (0 - lo) * sy
    parts = [f"<line x1='{P}' x2='{W - P}' y1='{y0:.1f}' y2='{y0:.1f}' stroke='#3a3f4a' stroke-dasharray='3 3'/>"]
    for k, s in series.items():
        if not s:
            continue
        eq = np.r_[0, np.cumsum(s)]
        pts = " ".join(f"{P + i * sx:.1f},{H - P - (v - lo) * sy:.1f}" for i, v in enumerate(eq))
        parts.append(f"<polyline points='{pts}' fill='none' stroke='{colors[k]}' stroke-width='2'/>")
    leg = " ".join(f"<span style='color:{colors[k]}'>■ Regel {k} ({sum(s):+.1f} R)</span>" for k, s in series.items() if s)
    return (f"<svg viewBox='0 0 {W} {H}' class='eq' preserveAspectRatio='none'>{''.join(parts)}</svg>"
            f"<div class='note'>{leg} · x = Trade-Nr., y = kumuliert R nach Kosten (Linie = 0)</div>")


def main(out: Path) -> None:
    cfg = load_config()
    sp, lp, sc = SessionParams.from_cfg(cfg), LevelParams.from_cfg(cfg), ScenarioParams.from_cfg(cfg)
    df = D.load_history(data_dir(cfg))
    lv0 = compute_levels(build_sessions(df, sp), lp)
    ref = load_reference()
    lv = apply_mmt(lv0, ref)
    mx = build_matrices(df, sp, lv.index)
    ev = session_events(mx, lv, sc, sp.ivb_minutes)
    ok = ev["complete"].to_numpy(bool) & lv["ext_avg_up"].notna().to_numpy() & (mx.length == 390)
    pool = lv.index[ok]
    basis = lv.index[lv["level_src"].str.startswith("MMT") & lv["complete"]]
    E = ev.loc[basis]
    n_b = len(basis)
    rng = f"{basis.min():%d.%m.%Y} – {basis.max():%d.%m.%Y}"

    # ------------------------------------------------------------------ Daten für den Chart (im Browser)
    P = lv.loc[pool]
    w = P["ivb_width"].to_numpy(float)
    mid = P["ivb_mid"].to_numpy(float)
    c5 = pd.DataFrame(mx.rows(pool).close).ffill(axis=1).to_numpy()[:, 4::5]
    rel = np.round((c5 - mid[:, None]) / w[:, None] * 100)
    path = [[None if not np.isfinite(x) else int(x) for x in r] for r in rel]
    T = {}
    for c in TCOLS:
        T[c] = ev.loc[pool, f"t_{c}"].astype(int).tolist()
    T["ivb_high"] = ev.loc[pool, "t_out_up"].astype(int).tolist()
    T["ivb_low"] = ev.loc[pool, "t_out_dn"].astype(int).tolist()
    R = {k: [None if not np.isfinite(v) else int(round(v)) for v in ((P[k] - P["ivb_mid"]) / P["ivb_width"] * 100)]
         for k in LKEYS}

    p_bt = BTParams(min_rr=float(cfg["backtest"]["min_rr"]), min_rr_enabled=bool(cfg["backtest"]["min_rr_enabled"]),
                    fee_pct=float(cfg["backtest"]["fee_pct"]), slippage_pct=float(cfg["backtest"]["slippage_pct"]))
    p_all = BTParams(**{**p_bt.__dict__, "min_rr_enabled": False})
    tr_all = run(mx, lv, ev, p_all, sp.ivb_minutes, days=basis)
    tr_rr = run(mx, lv, ev, p_bt, sp.ivb_minutes, days=basis)

    charts = {}
    for d in basis:
        i = mx.index.get_loc(d)
        o, h, l, c = mx.open[i], mx.high[i], mx.low[i], mx.close[i]
        bars = []
        for k in range(78):
            s = slice(5 * k, 5 * k + 5)
            if not np.isfinite(h[s]).any():
                bars.append(None)
                continue
            oo = o[s][np.isfinite(o[s])][0]
            cc = c[s][np.isfinite(c[s])][-1]
            bars.append([round(float(oo), 1), round(float(np.nanmax(h[s])), 1), round(float(np.nanmin(l[s])), 1),
                         round(float(cc), 1)])
        row = lv.loc[d]
        trades = []
        if len(tr_all):
            for _, t in tr_all[tr_all["session"] == d].iterrows():
                trades.append({"r": t["rule"], "s": t["side"], "em": int(t["entry_m"]), "xm": int(t["exit_m"]),
                               "e": round(float(t["entry"]), 1), "sl": round(float(t["sl"]), 1),
                               "tp": round(float(t["tp"]), 1), "x": round(float(t["exit"]), 1),
                               "R": round(float(t["R"]), 2), "why": t["exit_reason"]})
        charts[f"{d:%Y-%m-%d}"] = {
            "o": int(row["open_utc"].timestamp() * 1000), "src": row["level_src"], "scen": ev.at[d, "scenario"],
            "lv": {k: (None if pd.isna(row.get(k)) else round(float(row[k]), 1)) for k in LKEYS},
            "c": bars, "tr": trades}

    DATA = {"days": [f"{d:%Y-%m-%d}" for d in pool], "mmt": [int(d in basis) for d in pool],
            "scen": ev.loc[pool, "scenario"].tolist(), "T": T, "R": R, "P": path, "charts": charts,
            "style": {k: [v[0], v[1], v[2]] for k, v in LEVEL_STYLE.items()}, "scenarios": SCENARIOS}

    sec = {"chart": CHART_HTML}

    # ------------------------------------------------------------------ Statistik
    def ci(k, n):
        lo, hi = wilson(k, n)
        return f"{lo * 100:.0f}–{hi * 100:.0f} %" if n else "–"

    cnt = E["scenario"].value_counts().reindex(list(SCENARIOS)).fillna(0).astype(int)
    scen_bars = hbars([(SCENARIOS[k], v / n_b, f"{v / n_b * 100:.0f} % · n={v} · {ci(v, n_b)}") for k, v in cnt.items()])
    lr = level_reactions(E)
    lvr = level_vs_random(mx, lv, basis)
    rows = []
    sub_mx = mx.rows(basis)
    L = lv.loc[basis]
    W = L["ivb_width"].to_numpy(float)
    for col, mode in [("ivb_high", "res"), ("ivb_low", "sup"), ("prot_up", "res"), ("prot_dn", "sup"),
                      ("ext_avg_up", "res"), ("ext_avg_dn", "sup"), ("pd_ivb_high", "res"), ("pd_ivb_low", "sup")]:
        for tf in (0, 5, 15):
            r, c = with_controls(sub_mx, L[col].to_numpy(float), W, PatternParams(mode=mode, tol_pct=0.05, confirm_tf=tf))
            k = int((r["out1"] == "Ziel").sum())
            rows.append({"Level": LEVEL_STYLE[col][0], "Drehung": "Short" if mode == "res" else "Long",
                         "Bestätigung": "keine" if tf == 0 else f"{tf}m-Close", "Fälle": len(r),
                         "1R vor SL %": k / len(r) * 100 if len(r) else np.nan, "95 %-Bereich": ci(k, len(r)),
                         "Zufall %": (c["out1"] == "Ziel").mean() * 100 if len(c) else np.nan,
                         "Ø R nach Kosten": r["R1"].mean() if len(r) else np.nan})
    sec["statistik"] = f"""
<h2>Statistik · {n_b} Sessions mit MMT-Werten</h2>
<p class='lead'>{rng}. Unter 30 Fällen sind alle Quoten grob – die 95-%-Bereiche zeigen, wie grob.</p>
<div class='grid2'><div class='card'><h3>Wie verlief die Session? (Szenario)</h3>{scen_bars}
<p class='note'>A keine PROT-Seite berührt · B Ausbruch mit Akzeptanz ({sc.accept_bars}×{sc.accept_tf_minutes}m-Close jenseits PROT), kein Rücklauf · C PROT gestochen, 15m-Close zurück in der IVB · D STD-2 erreicht · E beide PROT-Seiten · F Akzeptanz, danach Rücklauf · G Rest.</p></div>
<div class='card'><h3>Fade an EXT AVG</h3>{table(fade_at_ext(E), {'EXT AVG berührt': '{:.0f}', 'Fade zurück in IVB %': '{:.0f}', 'weiter bis STD-1 %': '{:.0f}'})}
<p class='note'>Fade = nach der ersten Berührung schließt eine 1m-Kerze wieder in der IVB.</p></div></div>
<div class='card'><h3>Verhalten bei Berührung</h3>
{table(lr, {'Berührt n': '{:.0f}', 'Berührt %': '{:.0f}', 'Weiter zum nächsten %': '{:.0f}', 'Zurück in IVB %': '{:.0f}', 'Median Minute': '{:.0f}'})}
<p class='note'>„Weiter“ und „Zurück in IVB“ beziehen sich auf die Sessions, die das Level berührt haben. Median Minute ab Session-Open.</p></div>
<div class='card'><h3>Halten die Levels besser als Zufall?</h3>
{table(lvr, {'Berührungen': '{:.0f}', 'hält %': '{:.0f}', 'Zufall hält %': '{:.0f}', 'Vorteil pp': '{:+.0f}', 'z': '{:+.1f}'})}
<p class='note'>Gehalten = Preis dreht 0,25 IVB-Breiten zurück, bevor er 0,25 Breiten durch das Level läuft. Zufall = dieselbe Messung an Level ± 0,25 / 0,5 Breiten. Erst ab |z| ≥ 2 ist ein Unterschied wahrscheinlich echt.</p></div>
<div class='card'><h3>Muster: Drehung am Level</h3>
{table(pd.DataFrame(rows), {'Fälle': '{:.0f}', '1R vor SL %': '{:.0f}', 'Zufall %': '{:.0f}', 'Ø R nach Kosten': '{:+.2f}'})}
<p class='note'>Preis läuft bis 0,05 % an das Level, optional bestätigt ein Close zurück die Drehung; Entry zum Close, SL hinter dem Extrem + 0,05 Breiten. Zufall = dieselben Regeln an Level ± 0,25 / 0,5 Breiten.</p></div>"""

    # ------------------------------------------------------------------ Backtest
    def mtable(tr):
        mrow = []
        for rule in ["Alle", "B", "C", "D"]:
            t = tr if rule == "Alle" or tr.empty else tr[tr["rule"] == rule]
            mt = metrics(t if len(t) else None)
            mrow.append({"Regel": rule, **mt, "Ø R vor Kosten": t["R_brutto"].mean() if len(t) else np.nan})
        return table(pd.DataFrame(mrow), {"Trades": "{:.0f}", "Trefferquote %": "{:.0f}", "Ø R": "{:+.2f}",
                                          "Summe R": "{:+.1f}", "Profit-Faktor": "{:.2f}", "Max. Drawdown R": "{:.1f}",
                                          "Längste Verlustserie": "{:.0f}", "Ø R vor Kosten": "{:+.2f}"})

    def clock(d, m):
        return f"{(lv.at[d, 'open_utc'] + pd.Timedelta(minutes=int(m))).tz_convert('Europe/Berlin'):%H:%M}"

    tv = pd.DataFrame()
    if len(tr_all):
        tv = pd.DataFrame({"Datum": [day(x) for x in tr_all["session"]], "Regel": tr_all["rule"], "Richtung": tr_all["side"],
                           "Entry": [clock(x, m) for x, m in zip(tr_all["session"], tr_all["entry_m"])],
                           "Preis": tr_all["entry"], "SL": tr_all["sl"], "TP": tr_all["tp"], "CRV": tr_all["crv"],
                           "Ausstieg": tr_all["exit_reason"], "R": tr_all["R"]})
    eq = {k: (tr_all.loc[tr_all["rule"] == k, "R"].tolist() if len(tr_all) else []) for k in "BCD"}
    dkeys = [f"{x:%Y-%m-%d}" for x in tr_all["session"]] if len(tr_all) else []
    sec["backtest"] = f"""
<h2>Backtest · Regeln B, C, D · {n_b} MMT-Sessions</h2>
<div class='rules'>
<div class='card rule'><h3><span class='tag' style='background:#42A5F5'>B</span> Ausbruch mit Akzeptanz</h3>
<dl><dt>Bedingung</dt><dd>{sc.accept_bars} aufeinanderfolgende {sc.accept_tf_minutes}m-Closes jenseits PROT (Akzeptanz)</dd>
<dt>Entry</dt><dd>Limit an PROT beim ersten Retest nach der Akzeptanz, in Ausbruchsrichtung</dd>
<dt>Stop</dt><dd>IVB-Rand (High bei Long, Low bei Short)</dd><dt>Ziel</dt><dd>EXT AVG derselben Seite</dd></dl></div>
<div class='card rule'><h3><span class='tag' style='background:#FFB74D'>C</span> Gescheiterter Ausbruch</h3>
<dl><dt>Bedingung</dt><dd>PROT gestochen, aber <b>keine</b> Akzeptanz; danach schließt eine 15m-Kerze wieder in der IVB</dd>
<dt>Entry</dt><dd>Market zum Close dieser 15m-Kerze, gegen die Ausbruchsrichtung</dd>
<dt>Stop</dt><dd>Extrem des Ausbruchs (Hoch bzw. Tief seit IVB-Ende)</dd><dt>Ziel</dt><dd>IVB-Mitte</dd></dl></div>
<div class='card rule'><h3><span class='tag' style='background:#BA68C8'>D</span> Fade an EXT AVG</h3>
<dl><dt>Bedingung</dt><dd>Preis erreicht EXT AVG</dd><dt>Entry</dt><dd>Limit an EXT AVG, gegen die Bewegung</dd>
<dt>Stop</dt><dd>STD-1 derselben Seite</dd><dt>Ziel</dt><dd>PROT derselben Seite</dd></dl></div>
</div>
<div class='card'><h3>Für alle Regeln</h3><ul class='tight'>
<li>Ausführung auf 1m-Kerzen. Ein Limit gilt als gefüllt, sobald eine Kerze das Level berührt.</li>
<li>In der Entry-Minute zählt nur der Stop; SL und TP in derselben Minute = Stop (Reihenfolge in der Kerze unbekannt → vorsichtig).</li>
<li>Eine Position zur Zeit; je Regel und Seite höchstens ein Trade pro Session; keine neuen Entries ab Minute 360 (21:30 Berliner Zeit); offen am Session-Ende → Close der letzten Minute.</li>
<li>Kosten {p_bt.fee_pct:.3f} % Gebühr + {p_bt.slippage_pct:.3f} % Slippage je Seite, umgerechnet in R (1 R = Abstand Entry → Stop).</li>
<li>Mindest-CRV {p_bt.min_rr:.0f} R (Abstand zum Ziel / Abstand zum Stop) – Trades darunter werden ausgelassen. Unten beide Varianten.</li></ul></div>
<div class='grid2'><div class='card'><h3>Mit Mindest-CRV {p_bt.min_rr:.0f} R</h3>{mtable(tr_rr)}</div>
<div class='card'><h3>Ohne Mindest-CRV</h3>{mtable(tr_all)}{equity_svg(eq)}</div></div>
<div class='card'><h3>Alle Trades (ohne Mindest-CRV) · Zeile antippen → im Chart ansehen</h3>
{table(tv, {"Preis": "{:,.0f}", "SL": "{:,.0f}", "TP": "{:,.0f}", "CRV": "{:.1f}", "R": "{:+.2f}"}, rowattr=lambda i: f"class='go' data-day='{dkeys[i]}'") if len(tv) else '<p>keine Trades</p>'}
<p class='note'>Bei {n_b} Sessions sagt das Ergebnis wenig – ein einzelner Trade verschiebt die Summe deutlich. Auf der ganzen Historie (angenäherte Levels) lag B nach Kosten bei etwa −0,4 R je Trade, C leicht positiv, D um 0.</p></div>"""

    # ------------------------------------------------------------------ Sessions
    srows = pd.DataFrame({"Datum": [day(x) for x in basis], "Szenario": E["scenario"].map(SCENARIOS).values,
                          "Levels": lv.loc[basis, "level_src"].values, "IVB High": lv.loc[basis, "ivb_high"].values,
                          "IVB Low": lv.loc[basis, "ivb_low"].values, "Breite $": lv.loc[basis, "ivb_width"].values,
                          "PROT UP": lv.loc[basis, "prot_up"].values, "PROT DN": lv.loc[basis, "prot_dn"].values,
                          "EXT AVG UP": lv.loc[basis, "ext_avg_up"].values, "EXT AVG DN": lv.loc[basis, "ext_avg_dn"].values,
                          "Lage zum Vortag": lv.loc[basis, "pd_position"].values})[::-1]
    skeys = [f"{x:%Y-%m-%d}" for x in basis[::-1]]
    sec["sessions"] = f"""
<h2>Sessions mit MMT-Werten ({n_b})</h2><p class='lead'>Zeile antippen → Session im Chart.</p>
<div class='card'>{table(srows, {c: '{:,.0f}' for c in ['IVB High', 'IVB Low', 'Breite $', 'PROT UP', 'PROT DN', 'EXT AVG UP', 'EXT AVG DN']}, rowattr=lambda i: f"class='go' data-day='{skeys[i]}'")}</div>"""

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
<div class='card'>{table(agg, {'Werte': '{:.0f}', 'Ø |Diff| $': '{:,.1f}', 'Ø |Diff| %': '{:.2f}', 'exakt (< 0,1 $)': '{:.0f} %'})}
<p class='note'>IVB und Vortags-IVB stimmen exakt. PROT und EXT/STD kalibriert MMT selbst; deshalb nutzt das Dashboard an diesen Tagen die eingetragenen MMT-Werte. In der Historie (Chart-Basis „ganze Historie“) sind PROT/EXT angenähert.</p></div>"""

    tabs = [("chart", "Chart"), ("statistik", "Statistik"), ("backtest", "Backtest"), ("sessions", "Sessions"),
            ("validierung", "Validierung")]
    nav = "".join(f"<a href='#{k}' data-t='{k}'>{v}</a>" for k, v in tabs)
    body = "".join(f"<section id='s-{k}' class='tab'>{sec[k]}</section>" for k, _ in tabs)
    page = (TEMPLATE.replace("__NAV__", nav).replace("__BODY__", body)
            .replace("__DATA__", json.dumps(DATA, separators=(",", ":")).replace("</", "<\\/"))
            .replace("__STAND__", f"Daten bis {df['ts'].iloc[-1]:%d.%m.%Y} · {n_b} Sessions mit MMT-Werten"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    print(f"geschrieben: {out} ({out.stat().st_size / 1e6:.1f} MB) · Pool {len(pool)} Sessions")


CHART_HTML = """
<div class='hl'><h2 id='h1'></h2><h2 id='h2' class='h2'></h2><p id='h3' class='h3'></p></div>
<div class='ctl'>
 <div class='grp'><button id='prev' aria-label='Tag zurück'>‹</button><select id='day'></select><button id='next' aria-label='Tag vor'>›</button></div>
 <div class='grp seg' id='basis'><button data-v='mmt'>MMT-Sessions</button><button data-v='hist'>ganze Historie</button></div>
 <label class='chk'><input type='checkbox' id='o_status'> gleicher Status</label>
 <label class='chk' id='kwrap'>nächste <input type='range' id='o_k' min='20' max='300' step='10' value='60'> <b id='kv'>60</b></label>
 <label class='chk'><input type='checkbox' id='o_ghost' checked> Rest der Session</label>
 <label class='chk'><input type='checkbox' id='o_tr'> Trades</label>
</div>
<div class='main'>
 <aside class='side'>
  <div class='sideh'><b>Levels</b><small id='stat'></small></div>
  <div id='list'></div>
  <div id='detail' class='detail'></div>
 </aside>
 <div class='chartbox'>
  <div class='leg'><span><i class='sw s1'></i>Hälfte der Vergleichsfälle hier</span><span><i class='sw s2'></i>die meisten (80 %)</span><span><i class='sw s3'></i>Median</span><span id='nfan' class='mut'></span></div>
  <canvas id='cv'></canvas>
  <div class='scrub'><button id='play' aria-label='Abspielen'>▶</button><button id='mm' aria-label='5 Minuten zurück'>−5</button>
   <input type='range' id='m' min='15' max='390' step='5' value='120'><button id='mp' aria-label='5 Minuten vor'>+5</button><b id='mt'></b></div>
 </div>
</div>"""

TEMPLATE = r"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>IVB-Dashboard BTC</title>
<style>
/* VOICE: nüchterner Trading-Desk; Zahlen zuerst, der Satz darüber sagt, was sie bedeuten
   IDEA: eine Session zu jeder Uhrzeit ansehen – was ist schon passiert, was passierte in vergleichbaren Sessions danach
   PICTURE: Session-Kerzen bis „jetzt“, danach Fächer aus Vergleichsfällen, links die Levels als Leiter
   COLOUR and TYPE: dunkles Terminal #0E1117, IVB-Gold, PROT/EXT-Pink, Fächer Türkis; Systemschrift, Ziffern tabellarisch
   LAYOUT: Satz oben, links Level-Leiter mit Quoten, rechts großer Chart mit Zeit-Regler */
:root{color-scheme:dark;--bg:#0E1117;--card:#151922;--card2:#1B2029;--ink:#E6E6E6;--mut:#8A93A2;--line:#262A33;--acc:#F2B705;--fan:38,166,154}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 Inter,system-ui,-apple-system,sans-serif;overflow-x:clip;font-variant-numeric:tabular-nums}
header{position:sticky;top:0;z-index:5;background:#0B0E13ee;backdrop-filter:blur(6px);border-bottom:1px solid var(--line);padding:8px max(2vw,12px);display:flex;gap:6px 16px;align-items:center;flex-wrap:wrap}
header h1{font-size:16px;margin:0}header small{color:var(--mut)}
nav{display:flex;gap:4px;overflow-x:auto;margin-left:auto}nav a{flex:none;color:var(--ink);text-decoration:none;padding:7px 14px;border-radius:8px;min-height:36px;display:flex;align-items:center}
nav a.on{background:var(--acc);color:#111;font-weight:600}
main{padding:14px max(2vw,12px) 60px;max-width:1600px;margin:auto}
h2{font-size:24px;line-height:1.2;margin:4px 0 8px}h3{font-size:16px;margin:0 0 8px}
.lead{color:#C9CED6}.note{color:var(--mut);font-size:13px}.mut{color:var(--mut)}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin:12px 0}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:12px}.grid2 .card{margin:0}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;white-space:nowrap}th{color:var(--mut);font-weight:500}
td.n{text-align:right}tr.go{cursor:pointer}tr.go:hover td{background:#1f2530}
.tab{display:none}.tab.on{display:block}
.hbars{display:grid;gap:6px}.hb{display:grid;grid-template-columns:minmax(0,190px) minmax(0,1fr) auto;gap:8px;align-items:center;font-size:13px}
.hb div{background:#0f131a;height:12px;border-radius:6px;overflow:hidden}.hb i{display:block;height:100%}.hb em{font-style:normal;color:var(--mut)}
.rules{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:12px}.rules .card{margin:0}
.tag{display:inline-block;color:#111;font-weight:700;border-radius:6px;padding:0 8px;margin-right:6px}
dl{display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 12px;margin:0;font-size:14px}dt{color:var(--mut)}dd{margin:0}
ul.tight{margin:0;padding-left:18px}ul.tight li{margin:3px 0}
.eq{width:100%;height:180px;margin-top:10px}
.hl h2{margin:0;font-size:clamp(19px,2.3vw,28px)}.hl .h2{color:#AEB4BE;font-weight:600}.h3{color:var(--mut);margin:6px 0 10px}
.ctl{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;margin:6px 0 10px}
.grp{display:flex;align-items:center;gap:4px}
button,select{background:var(--card2);color:var(--ink);border:1px solid var(--line);border-radius:8px;min-height:38px;padding:0 12px;font:inherit;cursor:pointer}
select{max-width:62vw}
.seg button.on{background:#203433;border-color:rgb(var(--fan));color:#c8fff7}
.chk{display:flex;align-items:center;gap:6px;color:#C9CED6;font-size:14px;min-height:38px}
.chk input[type=checkbox]{width:18px;height:18px;accent-color:rgb(var(--fan))}
.main{display:grid;grid-template-columns:minmax(0,340px) minmax(0,1fr);gap:12px}
@media(max-width:980px){.main{grid-template-columns:minmax(0,1fr)}.chartbox{order:-1}}
.side{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px;display:flex;flex-direction:column;gap:2px}
.sideh{display:flex;justify-content:space-between;align-items:baseline;gap:8px;padding:2px 4px 6px}.sideh small{color:var(--mut);text-align:right}
.lv{display:block;width:100%;text-align:left;background:transparent;border:1px solid transparent;border-radius:9px;padding:5px 8px;min-height:0}
.lv:hover{background:var(--card2)}.lv.sel{background:var(--card2);border-color:#3a4150}
.lv .t{display:flex;align-items:baseline;gap:8px}.lv .t b{font-weight:600;font-size:14px}.lv .px{color:var(--mut);font-size:13px}
.lv .p{margin-left:auto;font-size:18px;font-weight:700}.lv .s{display:flex;flex-wrap:wrap;gap:2px 8px;align-items:center;font-size:12px;color:var(--mut);margin-top:1px}
.chip{border-radius:5px;padding:0 6px;font-size:11.5px;background:#262b35;color:#cfd3da}.chip.hit{background:#1f3b2b;color:#81C784}
.pb{height:3px;background:#0f131a;border-radius:2px;margin-top:4px;overflow:hidden}.pb i{display:block;height:100%;background:rgb(var(--fan))}
.dot{width:9px;height:9px;border-radius:50%;display:inline-block;flex:none;align-self:center}
.price{display:flex;align-items:center;gap:8px;padding:3px 8px;color:var(--acc);font-weight:600;font-size:13px}.price:before,.price:after{content:"";flex:1;border-top:1px dashed #6b5a1a}
.detail{border-top:1px solid var(--line);margin-top:6px;padding:10px 6px 2px;font-size:14px}
.detail .big{font-size:30px;font-weight:700;line-height:1.1}.detail p{margin:6px 0}
.chartbox{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px;display:flex;flex-direction:column}
#cv{width:100%;display:block;touch-action:pan-y;cursor:crosshair}
.leg{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:13px;color:#C9CED6;padding:2px 4px 8px}.sw{display:inline-block;width:14px;height:10px;border-radius:2px;margin-right:6px;vertical-align:middle}
.s1{background:rgba(var(--fan),.45)}.s2{background:rgba(var(--fan),.18)}.s3{height:2px;background:rgb(var(--fan))}
.scrub{display:flex;align-items:center;gap:8px;padding:8px 4px 2px}.scrub input{flex:1;accent-color:rgb(var(--fan));height:30px}
.scrub b{min-width:120px;text-align:right;font-weight:600}
.mini{display:grid;gap:3px;margin-top:6px}.mini div{display:grid;grid-template-columns:minmax(0,1fr) 70px 38px;gap:6px;align-items:center;font-size:12.5px}
.mini i{display:block;height:8px;background:#5C6BC0;border-radius:4px}.mini em{font-style:normal;color:var(--mut);text-align:right}
</style></head><body>
<header><h1>IVB-Dashboard · BTCUSDT-Perps</h1><small>__STAND__</small><nav>__NAV__</nav></header>
<main>__BODY__</main>
<script>
"use strict";
const D=__DATA__;
const TABS=['chart','statistik','backtest','sessions','validierung'];
function show(t){if(!TABS.includes(t))t='chart';
 document.querySelectorAll('.tab').forEach(s=>s.classList.toggle('on',s.id==='s-'+t));
 document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('on',a.dataset.t===t));
 if(t==='chart')requestAnimationFrame(draw)}
addEventListener('hashchange',()=>show(location.hash.slice(1)));

const $=id=>document.getElementById(id);
const N=D.days.length,IDX={};D.days.forEach((d,i)=>IDX[d]=i);
const CH=Object.keys(D.charts).sort();
const fmt=(x,d=0)=>x==null||!isFinite(x)?'–':x.toLocaleString('de-DE',{minimumFractionDigits:d,maximumFractionDigits:d});
const pct=x=>fmt(x*100)+' %';
const WD=['So','Mo','Di','Mi','Do','Fr','Sa'];
function dayLabel(d){const t=new Date(d+'T12:00:00Z');return WD[t.getUTCDay()]+' '+d.slice(8,10)+'.'+d.slice(5,7)+'.'+d.slice(0,4)}
function clock(o,m){return new Date(o+m*60000).toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit',timeZone:'Europe/Berlin'})}
function wilson(k,n){if(!n)return[NaN,NaN];const z=1.96,p=k/n,d=1+z*z/n,c=(p+z*z/(2*n))/d,h=z*Math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d;return[Math.max(0,c-h),Math.min(1,c+h)]}
function quant(a,q){if(!a.length)return NaN;const s=a.slice().sort((x,y)=>x-y),p=(s.length-1)*q,i=Math.floor(p);return s[i]+(s[Math.min(i+1,s.length-1)]-s[i])*(p-i)}
function words(p){return p<.15?'kaum wahrscheinlich':p<.35?'eher unwahrscheinlich':p<.65?'etwa offen':p<.85?'eher wahrscheinlich':'sehr wahrscheinlich'}
const kn=(t,M)=>t>=0&&t<M;
const LAD=['ext_avg','std1','std2','std3'],LADN=['','EXT AVG','STD-1','STD-2','STD-3'];
const LK=['std3_up','std2_up','std1_up','ext_avg_up','prot_up','ivb_high','ivb_mid','ivb_low','prot_dn','ext_avg_dn','std1_dn','std2_dn','std3_dn','pd_ivb_high','pd_ivb_mid','pd_ivb_low'];
const MAIN=new Set(['ivb_high','ivb_low','prot_up','prot_dn','ext_avg_up','ext_avg_dn','std1_up','std1_dn']);

function status(i,M){const T=D.T;const up=kn(T.prot_up[i],M),dn=kn(T.prot_dn[i],M);
 const side=up&&dn?3:up?1:dn?2:0;const au=kn(T.acc_up[i],M),ad=kn(T.acc_dn[i],M);
 const acc=side==1?au:side==2?ad:(au||ad);
 const lad=s=>{let l=0;LAD.forEach((k,j)=>{if(kn(T[k+'_'+s][i],M))l=j+1});return l};
 const lu=lad('up'),ld=lad('dn');return[side,acc?1:0,side==1?lu:side==2?ld:Math.max(lu,ld)]}
function statusText(s){if(!s[0])return'PROT nicht gebrochen';
 let t=['','PROT UP gebrochen','PROT DN gebrochen','PROT beidseitig gebrochen'][s[0]];
 t+=s[1]?' · Akzeptanz':' · keine Akzeptanz';if(s[2])t+=' · bis '+LADN[s[2]];return t}
function lastPath(i){const p=D.P[i];for(let j=p.length-1;j>=0;j--)if(p[j]!=null)return p[j];return null}

const S={day:CH[CH.length-1],M:120,basis:'mmt',status:false,stTouched:false,K:60,ghost:true,tr:false,sel:null,pinned:false,hover:null};
let C={};

function compute(){
 const d=S.day,ch=D.charts[d],di=IDX[d],M=S.M,k0=M/5-1,lv=ch.lv,w=lv.ivb_high-lv.ivb_low;
 const bar=ch.c[k0]||ch.c.slice(0,k0+1).filter(Boolean).pop();const price=bar[3];
 const me=status(di,M),mePos=(price-lv.ivb_mid)/w*100;
 let an=[];
 for(let i=0;i<N;i++){if(D.days[i]>=d)continue;if(S.basis==='mmt'&&!D.mmt[i])continue;
  if(D.P[i][k0]==null)continue;
  if(S.status){const s=status(i,M);if(s[0]!==me[0]||s[1]!==me[1]||s[2]!==me[2])continue}
  an.push(i)}
 const before=an.length;
 if(S.basis==='hist'&&an.length>S.K){an.sort((a,b)=>Math.abs(D.P[a][k0]-mePos)-Math.abs(D.P[b][k0]-mePos));an=an.slice(0,S.K)}
 let fan=null;
 if(an.length>=3&&k0<77){fan=[[k0,price,price,price,price,price]];for(let j=k0+1;j<78;j++){const v=[];for(const i of an){const a=D.P[i][j],b=D.P[i][k0];if(a!=null&&b!=null)v.push((a-b)/100*w)}
  fan.push([j,...[.1,.25,.5,.75,.9].map(q=>price+quant(v,q))])}}
 const L={};
 for(const k of LK){const v=lv[k];if(v==null)continue;const r={k,v,dist:(v-price)/price,dw:(v-price)/w};
  const t=D.T[k]?D.T[k][di]:undefined;
  r.hit=t!==undefined&&kn(t,M);r.t=t;r.later=t!==undefined&&t>=M;
  if(D.T[k]&&!r.hit){const pool=an.filter(i=>!kn(D.T[k][i],M)),hit=pool.filter(i=>D.T[k][i]>=M);
   r.n=pool.length;r.nk=hit.length;r.p=pool.length?hit.length/pool.length:NaN;r.ci=wilson(r.nk,r.n);
   r.med=hit.length?quant(hit.map(i=>D.T[k][i]-M),.5):NaN;
   const above=v>price;const fc=pool.map(i=>[lastPath(i),D.R[k][i]]).filter(x=>x[0]!=null&&x[1]!=null);
   r.beyond=fc.length?fc.filter(x=>above?x[0]>x[1]:x[0]<x[1]).length/fc.length:NaN}
  L[k]=r}
 const sc={};for(const i of an)sc[D.scen[i]]=(sc[D.scen[i]]||0)+1;
 C={d,ch,di,M,k0,lv,w,price,me,an,before,fan,L,sc};
 if(!S.sel||!L[S.sel]||(!S.pinned&&(L[S.sel].hit||isNaN(L[S.sel].p)))){
  let best=null;for(const r of Object.values(L)){if(r.hit||isNaN(r.p)||!MAIN.has(r.k))continue;if(!best||Math.abs(r.dist)<Math.abs(best.dist))best=r}
  S.sel=best?best.k:'ivb_mid'}
}

function render(){compute();const c=C,lv=c.lv,M=c.M,o=c.ch.o;
 const hi=lv.ivb_high,lo=lv.ivb_low,p=c.price;
 const where=p>hi?`${fmt((p-hi)/c.w,2)} IVB-Breiten über dem IVB-High`:p<lo?`${fmt((lo-p)/c.w,2)} IVB-Breiten unter dem IVB-Low`:`in der IVB, ${fmt((p-lo)/c.w*100)} % über dem Low`;
 $('h1').textContent=`${dayLabel(c.d)}, ${clock(o,Math.min(M,389))}: Preis ${fmt(p)} liegt ${where}.`;
 const r=c.L[S.sel],nm=D.style[S.sel][0];
 if(M>=390)$('h2').textContent='Session beendet – Regler zurückziehen, um zu sehen, was vorher absehbar war.';
 else if(r.hit)$('h2').textContent=`${nm} ist schon erreicht (${clock(o,r.t)}).`;
 else if(isNaN(r.p)||r.n<5)$('h2').textContent=`${nm}: nur ${r.n||0} passende Vergleichsfälle – zu wenig für eine Quote.`;
 else $('h2').textContent=`${nm} bis Session-Ende: ${words(r.p)} – ${pct(r.p)}.`;
 const bn=S.basis==='mmt'?'MMT-Sessions':'Sessions der Historie';
 $('h3').innerHTML=`${statusText(c.me)}. Aus <b>${c.an.length}</b> vergleichbaren ${bn} vor diesem Tag`+
  (S.status?' mit gleichem Status zur selben Uhrzeit':'')+(S.basis==='hist'&&c.before>c.an.length?`, davon die ${c.an.length} mit der ähnlichsten Lage zur IVB`:'')+'.'+
  (c.an.length<30?' <span style="color:#FFB74D">Unter 30 Fällen – Quoten sind grob.</span>':'');
 $('stat').textContent=`Levels: ${c.ch.src}`;
 $('mt').textContent=M>=390?'Session-Ende':clock(o,M)+' · +'+M+' min';
 $('nfan').textContent=c.fan?`aus ${c.an.length} Vergleichs-Sessions`:(M<390?'Fächer: zu wenige Fälle':'');
 const rows=Object.values(c.L).sort((a,b)=>b.v-a.v);let h='',pp=false;
 for(const x of rows){if(!pp&&x.v<p){h+=`<div class='price'>Preis ${fmt(p)}</div>`;pp=true}
  const st=D.style[x.k];let right='',chip='';
  if(x.hit){chip=`<span class='chip hit'>✓ ${clock(o,x.t)}</span>`;right='✓'}
  else if(!isNaN(x.p)){right=pct(x.p);chip=`<span class='chip'>offen</span>`}
  else if(x.p!==undefined){chip=`<span class='chip'>offen</span>`;right='–'}
  else chip=`<span class='chip'>Level</span>`;
  let truth='';if(S.ghost&&!x.hit&&x.t!==undefined&&M<390)truth=x.later?`→ tatsächlich ✓ ${clock(o,x.t)}`:'→ tatsächlich nicht';
  h+=`<button class='lv${x.k===S.sel?' sel':''}' data-k='${x.k}'><div class='t'><span class='dot' style='background:${st[1]}'></span><b>${st[0]}</b><span class='px'>${fmt(x.v)}</span><span class='p'>${right}</span></div>`+
   `<div class='s'>${chip}<span>${x.dist>=0?'+':''}${fmt(x.dist*100,2)} %</span>${!isNaN(x.p)?`<span>KI ${fmt(x.ci[0]*100)}–${fmt(x.ci[1]*100)}</span>`:''}<span>${truth}</span></div>`+
   (!isNaN(x.p)?`<div class='pb'><i style='width:${x.p*100}%'></i></div>`:'')+`</button>`}
 if(!pp)h+=`<div class='price'>Preis ${fmt(p)}</div>`;
 $('list').innerHTML=h;
 let dt=`<div class='mut'>${nm} · ${fmt(r.v)}</div>`;
 if(r.hit)dt+=`<div class='big'>✓</div><p>Heute erreicht um ${clock(o,r.t)}.</p>`;
 else if(!isNaN(r.p)){dt+=`<div class='big'>${pct(r.p)}</div><p>der Vergleichs-Sessions erreichten es bis Session-Ende (${r.nk} von ${r.n}; 95 %-Bereich ${fmt(r.ci[0]*100)}–${fmt(r.ci[1]*100)} %).</p>`;
  if(r.nk)dt+=`<p>Davon die Hälfte innerhalb von <b>${fmt(r.med)} min</b>.</p>`;
  if(!isNaN(r.beyond))dt+=`<p>Session-Close ${r.v>p?'darüber':'darunter'}: <b>${pct(r.beyond)}</b></p>`;
  if(S.ghost&&r.t!==undefined)dt+=`<p class='mut'>Tatsächlich an diesem Tag: ${r.later?'erreicht um '+clock(o,r.t):'nicht erreicht'}.</p>`}
 else if(r.p===undefined)dt+=`<p class='mut'>Mitte der IVB – nur als Orientierung.</p>`;
 else dt+=`<p class='mut'>Keine Vergleichsfälle, die das Level bis jetzt noch nicht berührt hatten.</p>`;
 const n=c.an.length;
 if(n){dt+=`<div class='mut' style='margin-top:10px'>Wie endeten die ${n} Vergleichs-Sessions?</div><div class='mini'>`+
  Object.keys(D.scenarios).map(k=>[k,(c.sc[k]||0)]).filter(x=>x[1]).sort((a,b)=>b[1]-a[1]).map(([k,v])=>`<div><span>${D.scenarios[k]}</span><i style='width:${v/n*70}px'></i><em>${fmt(v/n*100)} %</em></div>`).join('')+'</div>'}
 $('detail').innerHTML=dt;
 draw()}

const cv=$('cv'),cx=cv.getContext('2d');
function geom(W){const narrow=W<560;return{narrow,PL:narrow?44:58,PR:narrow?104:176,PT:22,PB:24}}
function draw(){if(!C.ch||!cv.offsetParent)return;
 const dpr=devicePixelRatio||1,W=cv.clientWidth,H=Math.max(380,Math.min(680,innerHeight-230));
 cv.style.height=H+'px';cv.width=W*dpr;cv.height=H*dpr;cx.setTransform(dpr,0,0,dpr,0,0);cx.clearRect(0,0,W,H);
 const c=C,lv=c.lv,M=c.M,o=c.ch.o,bars=c.ch.c,{narrow,PL,PR,PT,PB}=geom(W),pw=W-PL-PR,ph=H-PT-PB;
 let lo=Infinity,hi=-Infinity;const inc=v=>{if(v!=null&&isFinite(v)){lo=Math.min(lo,v);hi=Math.max(hi,v)}};
 bars.forEach((b,k)=>{if(b&&(S.ghost||k<=c.k0)){inc(b[1]);inc(b[2])}});
 if(c.fan)c.fan.forEach(f=>{inc(f[1]);inc(f[5])});
 ['ivb_high','ivb_low','prot_up','prot_dn'].forEach(k=>inc(lv[k]));inc(lv[S.sel]);
 const pad=(hi-lo)*.05;lo-=pad;hi+=pad;
 const X=m=>PL+m/390*pw,Y=v=>PT+(hi-v)/(hi-lo)*ph;
 cx.font='11px system-ui';cx.lineWidth=1;
 const step=niceStep((hi-lo)/6);for(let v=Math.ceil(lo/step)*step;v<hi;v+=step){const y=Math.round(Y(v))+.5;cx.strokeStyle='#1e232c';cx.beginPath();cx.moveTo(PL,y);cx.lineTo(PL+pw,y);cx.stroke();cx.fillStyle='#8A93A2';cx.textAlign='right';cx.fillText(fmt(v),PL-6,y+4)}
 cx.textAlign='center';for(let m=0;m<=390;m+=5){const t=clock(o,m);if(t.endsWith(':00')||m===0){const x=Math.round(X(m))+.5;cx.strokeStyle='#1a1f27';cx.beginPath();cx.moveTo(x,PT);cx.lineTo(x,PT+ph);cx.stroke();cx.fillStyle='#8A93A2';cx.fillText(t,x,H-7)}}
 cx.fillStyle='rgba(255,255,255,.035)';cx.fillRect(X(0),PT,X(15)-X(0),ph);
 cx.fillStyle='rgba(242,183,5,.06)';cx.fillRect(X(0),Y(lv.ivb_high),pw,Y(lv.ivb_low)-Y(lv.ivb_high));
 if(c.fan){const f=c.fan,xs=f.map(r=>X(r[0]*5+5));
  const band=(a,b,col)=>{cx.beginPath();f.forEach((r,i)=>i?cx.lineTo(xs[i],Y(r[a])):cx.moveTo(xs[i],Y(r[a])));for(let i=f.length-1;i>=0;i--)cx.lineTo(xs[i],Y(f[i][b]));cx.closePath();cx.fillStyle=col;cx.fill()};
  band(1,5,'rgba(38,166,154,.16)');band(2,4,'rgba(38,166,154,.32)');
  cx.beginPath();f.forEach((r,i)=>i?cx.lineTo(xs[i],Y(r[3])):cx.moveTo(xs[i],Y(r[3])));cx.strokeStyle='rgba(77,208,192,.95)';cx.lineWidth=2;cx.stroke()}
 const labels=[];
 for(const k of LK){const v=lv[k];if(v==null)continue;const y=Y(v),sel=k===S.sel;if((y<PT||y>PT+ph)&&!sel)continue;
  const st=D.style[k],r=c.L[k];cx.strokeStyle=st[1];cx.globalAlpha=sel?1:(r&&r.hit?.5:.8);cx.lineWidth=sel?2.4:(st[2]==='solid'?1.6:1.1);
  cx.setLineDash(st[2]==='solid'?[]:st[2]==='dot'?[2,3]:[6,4]);cx.beginPath();cx.moveTo(PL,Math.round(y)+.5);cx.lineTo(PL+pw,Math.round(y)+.5);cx.stroke();cx.setLineDash([]);cx.globalAlpha=1;
  let tx=st[0];if(r){if(r.hit)tx+=' ✓';else if(!isNaN(r.p))tx+=' '+fmt(r.p*100)+'%'}
  labels.push({y:Math.min(Math.max(y,PT+8),PT+ph-8),tx,col:st[1],sel,price:fmt(v)})}
 labels.sort((a,b)=>a.y-b.y);for(let i=1;i<labels.length;i++)if(labels[i].y-labels[i-1].y<15)labels[i].y=labels[i-1].y+15;
 const ov=labels.length?labels[labels.length-1].y-(PT+ph-6):0;if(ov>0)labels.forEach(l=>l.y-=ov);
 cx.font=(narrow?'10.5px':'11.5px')+' system-ui';cx.textAlign='left';
 for(const l of labels){const t=narrow?l.tx:l.tx+'  '+l.price,tw=Math.min(cx.measureText(t).width+8,PR-6);cx.fillStyle=l.sel?l.col:'rgba(14,17,23,.9)';
  cx.fillRect(PL+pw+4,l.y-7.5,tw,15);cx.fillStyle=l.sel?'#111':l.col;cx.save();cx.beginPath();cx.rect(PL+pw+4,l.y-8,tw,16);cx.clip();cx.fillText(t,PL+pw+8,l.y+4);cx.restore()}
 const bw=Math.max(1,pw/78*.66);
 bars.forEach((b,k)=>{if(!b)return;const past=k<=c.k0;if(!past&&!S.ghost)return;
  const up=b[3]>=b[0],x=X(k*5+2.5);cx.globalAlpha=past?1:.22;const col=up?'#26A69A':'#EF5350';cx.strokeStyle=col;cx.fillStyle=col;cx.lineWidth=1;
  cx.beginPath();cx.moveTo(Math.round(x)+.5,Y(b[1]));cx.lineTo(Math.round(x)+.5,Y(b[2]));cx.stroke();
  const y1=Y(Math.max(b[0],b[3])),y2=Y(Math.min(b[0],b[3]));cx.fillRect(x-bw/2,y1,bw,Math.max(1,y2-y1))});
 cx.globalAlpha=1;
 if(S.tr)for(const t of c.ch.tr){if(t.em>=M&&!S.ghost)continue;const x1=X(t.em),x2=X(Math.max(t.xm,t.em+3)),long=t.s==='Long',col=t.R>0?'#81C784':'#E57373';
  cx.setLineDash([3,3]);cx.lineWidth=1;cx.strokeStyle='#E57373';cx.beginPath();cx.moveTo(x1,Y(t.sl));cx.lineTo(x2,Y(t.sl));cx.stroke();cx.strokeStyle='#81C784';cx.beginPath();cx.moveTo(x1,Y(t.tp));cx.lineTo(x2,Y(t.tp));cx.stroke();cx.setLineDash([]);
  cx.strokeStyle=col;cx.lineWidth=1.6;cx.beginPath();cx.moveTo(x1,Y(t.e));cx.lineTo(x2,Y(t.x));cx.stroke();
  const y=Y(t.e);cx.fillStyle=long?'#26A69A':'#EF5350';cx.beginPath();if(long){cx.moveTo(x1,y);cx.lineTo(x1-6,y+10);cx.lineTo(x1+6,y+10)}else{cx.moveTo(x1,y);cx.lineTo(x1-6,y-10);cx.lineTo(x1+6,y-10)}cx.fill();
  cx.fillStyle='#ddd';cx.font='11px system-ui';cx.textAlign='left';cx.fillText(`${t.r} ${t.s} ${t.R>0?'+':''}${fmt(t.R,2)} R`,x1+7,long?y+20:y-14)}
 if(M<390){const x=Math.round(X(M))+.5;cx.strokeStyle='#cfd3da';cx.setLineDash([3,3]);cx.lineWidth=1;cx.beginPath();cx.moveTo(x,PT);cx.lineTo(x,PT+ph);cx.stroke();cx.setLineDash([]);
  cx.fillStyle='#cfd3da';cx.textAlign='center';cx.font='12px system-ui';cx.fillText('jetzt '+clock(o,M),x,PT-7);
  cx.fillStyle='#F2B705';cx.beginPath();cx.arc(X(M),Y(c.price),3.5,0,7);cx.fill()}
 if(S.hover){const [hx,hy]=S.hover;if(hx>=PL&&hx<=PL+pw&&hy>=PT&&hy<=PT+ph){
  cx.strokeStyle='rgba(255,255,255,.35)';cx.lineWidth=1;cx.setLineDash([2,3]);cx.beginPath();cx.moveTo(hx,PT);cx.lineTo(hx,PT+ph);cx.moveTo(PL,hy);cx.lineTo(PL+pw,hy);cx.stroke();cx.setLineDash([]);
  const v=hi-(hy-PT)/ph*(hi-lo),m=Math.round((hx-PL)/pw*390);
  tag(fmt(v),2,hy,'left');tag(clock(o,m),hx,H-12,'center');
  const lines=[];const k=Math.min(77,Math.max(0,Math.floor(m/5)));const b=bars[k];
  if(b&&(k<=c.k0||S.ghost))lines.push(`${clock(o,k*5)}  O ${fmt(b[0])}  H ${fmt(b[1])}  T ${fmt(b[2])}  C ${fmt(b[3])}${k>c.k0?'  (danach)':''}`);
  if(c.fan&&m>M){const f=c.fan.find(r=>r[0]*5+5>=m)||c.fan[c.fan.length-1];lines.push(`Vergleichsfälle um ${clock(o,f[0]*5+5)}: Hälfte ${fmt(f[2])}–${fmt(f[4])}, Median ${fmt(f[3])}`)}
  if(lines.length){cx.font='12px system-ui';const tw=Math.max(...lines.map(s=>cx.measureText(s).width))+16,bx=Math.max(PL,Math.min(hx+12,PL+pw-tw)),by=Math.max(PT,hy-24-lines.length*17);
   cx.fillStyle='rgba(20,24,32,.95)';cx.fillRect(bx,by,tw,lines.length*17+8);cx.fillStyle='#E6E6E6';cx.textAlign='left';lines.forEach((s,i)=>cx.fillText(s,bx+8,by+17+i*17))}}}
}
function tag(t,x,y,al){cx.font='11px system-ui';const w=cx.measureText(t).width+8;const bx=al==='center'?x-w/2:x;cx.fillStyle='#2b313c';cx.fillRect(bx,y-8,w,16);cx.fillStyle='#fff';cx.textAlign='left';cx.fillText(t,bx+4,y+4)}
function niceStep(r){const p=Math.pow(10,Math.floor(Math.log10(r))),n=r/p;return(n<1.5?1:n<3.5?2:n<7.5?5:10)*p}

const sel=$('day');sel.innerHTML=CH.slice().reverse().map(d=>`<option value='${d}'>${dayLabel(d)} · ${D.scenarios[D.charts[d].scen]}</option>`).join('');
function setDay(d){S.day=d;sel.value=d;S.pinned=false;render()}
sel.onchange=()=>setDay(sel.value);
$('prev').onclick=()=>{const i=CH.indexOf(S.day);if(i>0)setDay(CH[i-1])};
$('next').onclick=()=>{const i=CH.indexOf(S.day);if(i<CH.length-1)setDay(CH[i+1])};
document.querySelectorAll('#basis button').forEach(b=>b.onclick=()=>{S.basis=b.dataset.v;if(!S.stTouched){S.status=S.basis==='hist';$('o_status').checked=S.status}syncCtl();render()});
function syncCtl(){document.querySelectorAll('#basis button').forEach(b=>b.classList.toggle('on',b.dataset.v===S.basis));$('kwrap').style.display=S.basis==='hist'?'flex':'none';
 document.querySelector("#basis [data-v=mmt]").textContent=`MMT-Sessions (${D.mmt.reduce((a,b)=>a+b,0)})`;
 document.querySelector("#basis [data-v=hist]").textContent=`ganze Historie (${N}, Levels angenähert)`}
$('o_status').onchange=e=>{S.status=e.target.checked;S.stTouched=true;render()};
$('o_k').oninput=e=>{S.K=+e.target.value;$('kv').textContent=S.K;render()};
$('o_ghost').onchange=e=>{S.ghost=e.target.checked;render()};
$('o_tr').onchange=e=>{S.tr=e.target.checked;draw()};
const mi=$('m');mi.oninput=()=>{S.M=+mi.value;render()};
const setM=v=>{S.M=Math.max(15,Math.min(390,v));mi.value=S.M;render()};
$('mm').onclick=()=>setM(S.M-5);$('mp').onclick=()=>setM(S.M+5);
let timer=null;function stop(){clearInterval(timer);timer=null;$('play').textContent='▶'}
$('play').onclick=()=>{if(timer)return stop();if(S.M>=390)setM(15);$('play').textContent='❚❚';timer=setInterval(()=>{if(S.M>=390)return stop();setM(S.M+5)},140)};
$('list').onclick=e=>{const b=e.target.closest('.lv');if(!b)return;S.sel=b.dataset.k;S.pinned=true;render()};
addEventListener('keydown',e=>{if(location.hash&&location.hash!=='#chart')return;const tg=e.target.tagName;if(tg==='SELECT'||(tg==='INPUT'&&e.target.type!=='range'))return;
 if(e.key==='ArrowRight'){setM(S.M+5);e.preventDefault()}if(e.key==='ArrowLeft'){setM(S.M-5);e.preventDefault()}});
cv.addEventListener('pointermove',e=>{const r=cv.getBoundingClientRect();S.hover=[e.clientX-r.left,e.clientY-r.top];requestAnimationFrame(draw)});
cv.addEventListener('pointerleave',()=>{S.hover=null;requestAnimationFrame(draw)});
addEventListener('resize',()=>requestAnimationFrame(draw));
document.querySelectorAll('tr.go').forEach(tr=>tr.onclick=()=>{if(D.charts[tr.dataset.day]){S.tr=true;$('o_tr').checked=true;location.hash='chart';setDay(tr.dataset.day)}});
syncCtl();setDay(S.day);show(location.hash.slice(1));
</script></body></html>"""

if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "export" / "index.html")
