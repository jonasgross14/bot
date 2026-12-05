"""Auswertungen über viele Sessions: Vergleichsfälle, Level-Verhalten, Filter."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .scenarios import EXT_LADDER, SIDES, status_at

LEVEL_NAMES = {"prot": "PROT", "ext_avg": "EXT AVG", "std1": "STD-1", "std2": "STD-2", "std3": "STD-3"}
LADDER_FULL = ("prot", *EXT_LADDER)


def analogs(lv: pd.DataFrame, ev: pd.DataFrame, day: pd.Timestamp, M: int, *,
            use_quintile: bool = True, use_pd: bool = True, use_status: bool = True,
            pool: pd.Index | None = None) -> tuple[pd.Index, dict]:
    """Vergleichs-Sessions für ``day`` zum Snapshot ``M``.

    Nur abgeschlossene Sessions **vor** ``day`` (optional nur aus ``pool``). Bedingungen einzeln abschaltbar.
    Rückgabe: (Index der Vergleichs-Sessions, Status von ``day``).
    """
    st = status_at(ev, M)
    me = st.loc[day]
    mask = ev["complete"].to_numpy(bool) & (ev.index < day)
    if pool is not None:
        mask &= ev.index.isin(pool)
    if use_quintile and pd.notna(lv.at[day, "width_quintile"]):
        mask &= (lv["width_quintile"].reindex(ev.index) == lv.at[day, "width_quintile"]).to_numpy()
    if use_pd and lv.at[day, "pd_position"] is not None and pd.notna(lv.at[day, "pd_position"]):
        mask &= (lv["pd_position"].reindex(ev.index) == lv.at[day, "pd_position"]).to_numpy()
    if use_status:
        mask &= ((st["side"] == me["side"]) & (st["acc"] == me["acc"]) & (st["ladder"] == me["ladder"])).to_numpy()
    return ev.index[mask], me.to_dict()


def level_reactions(ev: pd.DataFrame) -> pd.DataFrame:
    """Wie reagiert der Preis an jedem Level? (je Seite)

    * Berührt: Anteil aller Sessions, die das Level erreichen.
    * Weiter: davon Anteil, der danach auch das nächste Level der Leiter erreicht.
    * Zurück in IVB: davon Anteil mit 1m-Close in der IVB nach der Berührung.
    * Ø/Median Minuten bis Berührung (ab Session-Open).
    """
    rows = []
    n = len(ev)
    last_in = ev["t_last_in"].to_numpy()
    for side in SIDES:
        for i, key in enumerate(LADDER_FULL):
            t = ev[f"t_{key}_{side}"].to_numpy()
            hit = t >= 0
            k = int(hit.sum())
            row = {"Seite": "UP" if side == "up" else "DN", "Level": LEVEL_NAMES[key], "Berührt n": k,
                   "Berührt %": hit.mean() * 100 if n else np.nan}
            if i + 1 < len(LADDER_FULL):
                tn = ev[f"t_{LADDER_FULL[i + 1]}_{side}"].to_numpy()
                row["Weiter zum nächsten %"] = ((tn >= t) & hit).sum() / k * 100 if k else np.nan
            else:
                row["Weiter zum nächsten %"] = np.nan
            row["Zurück in IVB %"] = ((last_in > t) & hit).sum() / k * 100 if k else np.nan
            row["Median Minute"] = float(np.median(t[hit])) if k else np.nan
            rows.append(row)
    return pd.DataFrame(rows)


def confluence(lv: pd.DataFrame, max_usd: float) -> pd.Series:
    """True, wenn ein PD-IVB-Level innerhalb ``max_usd`` von EXT AVG UP oder DN liegt."""
    pd_cols = ["pd_ivb_high", "pd_ivb_mid", "pd_ivb_low"]
    res = pd.Series(False, index=lv.index)
    for ext in ("ext_avg_up", "ext_avg_dn"):
        for c in pd_cols:
            res |= (lv[ext] - lv[c]).abs() <= max_usd
    return res


def time_to_targets(ev: pd.DataFrame) -> pd.DataFrame:
    """Lange Tabelle: Minuten vom PROT-Stich bis zum Erreichen von EXT AVG / STD-1 / STD-2."""
    rows = []
    for side in SIDES:
        tp = ev[f"t_prot_{side}"].to_numpy()
        for key in ("ext_avg", "std1", "std2"):
            t = ev[f"t_{key}_{side}"].to_numpy()
            ok = (t >= 0) & (tp >= 0)
            for v in (t[ok] - tp[ok]):
                rows.append({"Seite": "UP" if side == "up" else "DN", "Ziel": LEVEL_NAMES[key], "Minuten": v})
    return pd.DataFrame(rows)


def fade_at_ext(ev: pd.DataFrame) -> pd.DataFrame:
    """Fade-Quote an EXT AVG: nach Berührung von EXT AVG schließt der Preis wieder in der IVB."""
    rows = []
    for side in SIDES:
        t = ev[f"t_ext_avg_{side}"].to_numpy()
        hit = t >= 0
        k = int(hit.sum())
        back = (ev["t_last_in"].to_numpy() > t) & hit
        s1 = (ev[f"t_std1_{side}"].to_numpy() >= t) & hit
        rows.append({"Seite": "UP" if side == "up" else "DN", "EXT AVG berührt": k,
                     "Fade zurück in IVB %": back.sum() / k * 100 if k else np.nan,
                     "weiter bis STD-1 %": s1.sum() / k * 100 if k else np.nan})
    return pd.DataFrame(rows)
