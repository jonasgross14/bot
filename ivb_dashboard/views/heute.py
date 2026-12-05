"""IVB-Dashboard · Startseite (Heute).

Start:  streamlit run app.py
"""
import streamlit as st

from ivb import app_state as A
from ivb.charts import session_chart

A.data_panel()
sp, lp, sc = A.sidebar_params()

st.title("📈 Heute")
st.info("Ausbaustufe 1: Daten, Levels und Validierung. Die vollständige Seite „Heute“ "
        "(Live-Status, bedingte Quoten) folgt nach dem MMT-Abgleich.")

hist = A.load_hist()
if not len(hist):
    st.warning("Noch keine Daten – links unter „Daten“ auf „Daten aktualisieren“ klicken.")
    st.stop()
live, live_err = A.load_live(hist)
if live_err:
    st.caption(f"ℹ️ {live_err}")
bars = A.all_bars(hist, live)
lv = A.levels_for_display(sp, lp, bars, live)
tz, length = A.session_tz_and_len(sp)
row = lv.iloc[-1]
d = lv.index[-1]
st.plotly_chart(session_chart(bars, row, A.display_tz(), length, tf=A.get_cfg()["display"]["chart_tf_minutes"],
                              title=f"Letzte Session: {A.fmt_day(d)} · Levels: {row['level_src']}"),
                width="stretch", config={"scrollZoom": True, "displaylogo": False})
