"""Abgleich der berechneten Levels mit Referenzwerten (z. B. aus MMT)."""
from __future__ import annotations

import itertools
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from .config import ROOT, LevelParams
from .levels import compute_levels

REF_PATH = ROOT / "reference" / "mmt_reference.yaml"

LABELS = {
    "ivb_high": "IVB High", "ivb_mid": "IVB Mid", "ivb_low": "IVB Low",
    "prot_up": "PROT UP", "prot_dn": "PROT DN",
    "ext_avg_up": "EXT AVG UP", "ext_avg_dn": "EXT AVG DN",
    "std1_up": "STD-1 UP", "std1_dn": "STD-1 DN", "std2_up": "STD-2 UP", "std2_dn": "STD-2 DN",
    "std3_up": "STD-3 UP", "std3_dn": "STD-3 DN",
    "pd_ivb_high": "PD IVB High", "pd_ivb_mid": "PD IVB Mid", "pd_ivb_low": "PD IVB Low",
}
EXT_KEYS = ["ext_avg_up", "ext_avg_dn", "std1_up", "std1_dn", "std2_up", "std2_dn", "std3_up", "std3_dn"]


def load_reference(path: Path = REF_PATH) -> dict[pd.Timestamp, dict[str, float]]:
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {pd.Timestamp(k): {kk: vv for kk, vv in v.items() if vv is not None} for k, v in raw.items()}


def compare(levels: pd.DataFrame, ref: dict[pd.Timestamp, dict[str, float]]) -> pd.DataFrame:
    """Lange Tabelle: Datum, Level, Referenz, berechnet, Differenz."""
    rows = []
    for d, vals in sorted(ref.items()):
        have = d in levels.index
        for key, rv in vals.items():
            cv = float(levels.at[d, key]) if have and key in levels.columns else np.nan
            rows.append({"Session": d.date(), "Level": LABELS.get(key, key), "key": key,
                         "MMT": rv, "Berechnet": cv, "Diff $": cv - rv,
                         "Diff %": (cv - rv) / rv * 100 if rv else np.nan})
    return pd.DataFrame(rows)


def variant_scan(sessions: pd.DataFrame, ref: dict, base: LevelParams,
                 lookbacks: list[int] | None = None) -> pd.DataFrame:
    """Mittlere absolute Abweichung der EXT-Levels zur Referenz für verschiedene Varianten."""
    lookbacks = lookbacks or [base.lookback]
    rows = []
    for lb, unit, pool, zero, ddof in itertools.product(
            lookbacks, ["width", "dollar"], ["separate", "pooled"], [True, False], [1, 0]):
        p = replace(base, lookback=lb, ext_unit=unit, ext_pool=pool, ext_include_zero=zero, ext_ddof=ddof)
        lv = compute_levels(sessions, p)
        c = compare(lv, ref)
        c = c[c["key"].isin(EXT_KEYS)].dropna(subset=["Berechnet"])
        if c.empty:
            continue
        rel = (c["Diff $"].abs() / c["MMT"] * 100)
        rows.append({"Lookback": lb, "Einheit": "Breiten" if unit == "width" else "$",
                     "Seiten": "getrennt" if pool == "separate" else "gemeinsam",
                     "Nullen": "mit" if zero else "ohne", "ddof": ddof,
                     "Ø |Diff| $": c["Diff $"].abs().mean(), "Ø |Diff| %": rel.mean(),
                     "max |Diff| $": c["Diff $"].abs().max(), "Werte": len(c)})
    return pd.DataFrame(rows).sort_values("Ø |Diff| %").reset_index(drop=True)
